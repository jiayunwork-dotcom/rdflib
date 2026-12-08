"""Tests for source tracking on :class:`rdflib.graph.Dataset`.

A source-tracked dataset is created with ``Dataset(track_sources=True)`` and
is only available for the in-memory store with ``default_union=False``.
These tests cover the two write entry points
(:meth:`~rdflib.graph.Dataset.replace_source` and
:meth:`~rdflib.graph.Dataset.update_source`), the read entry points
(:meth:`~rdflib.graph.Dataset.quads`, :meth:`~rdflib.graph.Dataset.query` and
:meth:`~rdflib.graph.Dataset.sources_for`), the write guard, blank-node
isolation, snapshot semantics, concurrency and pickling.
"""

from __future__ import annotations

import pickle
import threading
from typing import List, Set

import pytest

from rdflib.graph import DATASET_DEFAULT_GRAPH_ID, Dataset
from rdflib.plugins.stores.memory import Memory
from rdflib.plugins.stores.sparqlstore import SPARQLUpdateStore
from rdflib.query import Result
from rdflib.term import BNode, URIRef
from test.data import TEST_DATA_DIR

EX = "http://example.org/"
G2 = URIRef(EX + "g2")
G3 = URIRef(EX + "g3")
G4 = URIRef(EX + "g4")
S20 = (URIRef(EX + "s20"), URIRef(EX + "p20"), URIRef(EX + "o20"), G2)
S00 = (URIRef(EX + "s00"), URIRef(EX + "p00"), URIRef(EX + "o02"), None)

MORE_QUADS = TEST_DATA_DIR / "variants" / "more_quads.trig"
BNODE_REFS = TEST_DATA_DIR / "roundtrip" / "bnode_refs.trig"


@pytest.fixture
def trig_bytes() -> bytes:
    return MORE_QUADS.read_bytes()


@pytest.fixture
def bnode_bytes() -> bytes:
    return BNODE_REFS.read_bytes()


@pytest.fixture
def dataset(trig_bytes: bytes) -> Dataset:
    ds = Dataset(track_sources=True)
    ds.replace_source("org-a", trig_bytes)
    return ds


# ---------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------
def test_track_sources_flag() -> None:
    assert Dataset(track_sources=True).track_sources is True
    assert Dataset().track_sources is False
    assert Dataset(track_sources=False).track_sources is False


def test_accepts_in_memory_store_variants() -> None:
    Dataset(track_sources=True)
    Dataset(track_sources=True, store="default")
    Dataset(track_sources=True, store="Memory")
    Dataset(track_sources=True, store=Memory())


def test_rejects_default_union() -> None:
    with pytest.raises(ValueError):
        Dataset(track_sources=True, default_union=True)


def test_rejects_non_memory_store_string() -> None:
    with pytest.raises(ValueError):
        Dataset(track_sources=True, store="SPARQLStore")


def test_rejects_non_memory_store_instance() -> None:
    with pytest.raises(ValueError):
        Dataset(track_sources=True, store=SPARQLUpdateStore())


def test_untracked_dataset_behaves_as_before(trig_bytes: bytes) -> None:
    ds = Dataset()
    ds.parse(data=trig_bytes, format="trig")
    assert len(list(ds.quads())) == 8
    ds.add((URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o")))
    ds.remove((URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o")))
    with pytest.raises(PermissionError):
        ds.replace_source("a", trig_bytes)
    with pytest.raises(PermissionError):
        ds.sources_for(S00)
    with pytest.raises(PermissionError):
        ds.update_source(
            "a",
            "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }",
        )


# ---------------------------------------------------------------------
# replace_source
# ---------------------------------------------------------------------
def test_replace_source_returns_none(dataset: Dataset) -> None:
    assert (
        dataset.replace_source("org-b", b"@prefix ex: <http://example.org/> .") is None
    )


def test_replace_source_loads_quads(dataset: Dataset) -> None:
    quads = set(dataset.quads())
    assert len(quads) == 8
    assert S20 in quads
    assert S00 in quads
    # Default graph is represented by None, named graphs by their URIRef.
    for s, p, o, g in quads:
        if g is not None:
            assert isinstance(g, URIRef)


def test_replace_source_accepts_str_and_bytes(dataset: Dataset) -> None:
    text = MORE_QUADS.read_text()
    dataset.replace_source("org-b", text)
    assert dataset.sources_for(S20) == {"org-a", "org-b"}
    dataset.replace_source("org-b", MORE_QUADS.read_bytes())
    assert dataset.sources_for(S20) == {"org-a", "org-b"}


def test_overlapping_sources_share_quads(dataset: Dataset, trig_bytes: bytes) -> None:
    dataset.replace_source("org-b", trig_bytes)
    assert dataset.sources_for(S20) == {"org-a", "org-b"}
    assert len(set(dataset.quads())) == 8


def test_withdraw_one_source_keeps_other(dataset: Dataset, trig_bytes: bytes) -> None:
    dataset.replace_source("org-b", trig_bytes)
    empty = b"@prefix ex: <http://example.org/> .\n"
    dataset.replace_source("org-a", empty)
    # org-b still asserts every quad.
    assert len(set(dataset.quads())) == 8
    assert dataset.sources_for(S20) == {"org-b"}
    dataset.replace_source("org-b", empty)
    assert list(dataset.quads()) == []
    assert dataset.sources_for(S20) == set()


def test_replace_source_partial_overlap(dataset: Dataset) -> None:
    new_doc = (
        b"@prefix ex: <http://example.org/> .\n"
        b"ex:g2 { ex:s20 ex:p20 ex:o20 . ex:new ex:p ex:o }\n"
    )
    dataset.replace_source("org-a", new_doc)
    assert dataset.sources_for(S20) == {"org-a"}
    new_quad = (URIRef(EX + "new"), URIRef(EX + "p"), URIRef(EX + "o"), G2)
    assert dataset.sources_for(new_quad) == {"org-a"}
    # s21 was only asserted by org-a and is now gone.
    s21 = (URIRef(EX + "s21"), URIRef(EX + "p21"), URIRef(EX + "o21"), G2)
    assert dataset.sources_for(s21) == set()
    # g3 (only org-a) disappears entirely.
    assert all(g != G3 for s, p, o, g in dataset.quads())


def test_replace_rejects_bad_name(dataset: Dataset, trig_bytes: bytes) -> None:
    for bad in ["", None, 3, b"org"]:
        with pytest.raises(ValueError):
            dataset.replace_source(bad, trig_bytes)  # type: ignore[arg-type]


def test_replace_rejects_bad_data_type(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.replace_source("org-a", 123)  # type: ignore[arg-type]


def test_bad_trig_leaves_sources_unchanged(dataset: Dataset) -> None:
    before = set(dataset.quads())
    with pytest.raises(ValueError):
        dataset.replace_source("org-a", b"this is not trig {")
    assert set(dataset.quads()) == before
    assert dataset.sources_for(S20) == {"org-a"}


def test_named_graph_must_be_uriref() -> None:
    ds = Dataset(track_sources=True)
    with pytest.raises(ValueError):
        ds.replace_source(
            "a", b"@prefix ex: <http://example.org/> . _:g { ex:s ex:p ex:o }"
        )
    assert list(ds.quads()) == []


# ---------------------------------------------------------------------
# Blank node handling
# ---------------------------------------------------------------------
def test_bnodes_shared_within_one_import(bnode_bytes: bytes) -> None:
    ds = Dataset(track_sources=True)
    ds.replace_source("a", bnode_bytes)
    austin = URIRef(EX + "austin")
    austin_quads = [
        quad for quad in ds._source_tracker._source_quads["a"] if quad[3] == austin
    ]
    # In the source document _:austin appears both as a subject and as the
    # object of _:carson's foaf:knows; both occurrences must resolve to the
    # very same BNode object.
    bnode_subjects = {s for s, p, o, g in austin_quads if isinstance(s, BNode)}
    bnode_objects = {o for s, p, o, g in austin_quads if isinstance(o, BNode)}
    assert bnode_subjects and bnode_objects
    shared = bnode_subjects & bnode_objects
    assert shared, "same-label blank nodes must be identical within one import"
    # Repeated labels inside one import resolve to identical objects.
    seen = {}
    for term in (
        term
        for s, p, o, g in austin_quads
        for term in (s, o)
        if isinstance(term, BNode)
    ):
        label = term.toPython()
        if label in seen:
            assert seen[label] is term
        else:
            seen[label] = term


def test_bnodes_independent_between_imports(bnode_bytes: bytes) -> None:
    ds = Dataset(track_sources=True)
    ds.replace_source("a", bnode_bytes)
    ds.replace_source("b", bnode_bytes)
    a_bnodes = {
        term
        for s, p, o, g in ds._source_tracker._source_quads["a"]
        for term in (s, o)
        if isinstance(term, BNode)
    }
    b_bnodes = {
        term
        for s, p, o, g in ds._source_tracker._source_quads["b"]
        for term in (s, o)
        if isinstance(term, BNode)
    }
    assert a_bnodes
    assert b_bnodes
    assert a_bnodes.isdisjoint(b_bnodes)


def test_replacing_source_mints_new_bnodes(bnode_bytes: bytes) -> None:
    ds = Dataset(track_sources=True)
    ds.replace_source("a", bnode_bytes)
    first = {
        term
        for s, p, o, g in ds._source_tracker._source_quads["a"]
        for term in (s, o)
        if isinstance(term, BNode)
    }
    ds.replace_source("a", bnode_bytes)
    second = {
        term
        for s, p, o, g in ds._source_tracker._source_quads["a"]
        for term in (s, o)
        if isinstance(term, BNode)
    }
    assert first.isdisjoint(second)


# ---------------------------------------------------------------------
# sources_for
# ---------------------------------------------------------------------
def test_sources_for_quad_forms(dataset: Dataset) -> None:
    assert dataset.sources_for(S20) == {"org-a"}
    # Triple form means the default graph.
    assert dataset.sources_for(S00[:3]) == {"org-a"}
    # Graph instance is accepted as the fourth element.
    assert dataset.sources_for((*S20[:3], dataset.graph(G2))) == {"org-a"}
    # Default graph id is normalised to None.
    assert dataset.sources_for((*S00[:3], DATASET_DEFAULT_GRAPH_ID)) == {"org-a"}


def test_sources_for_unknown_quad_is_empty_set(dataset: Dataset) -> None:
    result = dataset.sources_for(
        (URIRef(EX + "nope"), URIRef(EX + "p"), URIRef(EX + "o"))
    )
    assert result == set()
    assert isinstance(result, set)


# ---------------------------------------------------------------------
# Write guard
# ---------------------------------------------------------------------
def test_dataset_mutation_interfaces_refused(dataset: Dataset) -> None:
    triple = (URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o"))
    with pytest.raises(PermissionError):
        dataset.add(triple)
    with pytest.raises(PermissionError):
        dataset.addN([(*triple, dataset.graph(G2))])
    with pytest.raises(PermissionError):
        dataset.remove((None, None, None))
    with pytest.raises(PermissionError):
        dataset.remove_graph(G2)
    with pytest.raises(PermissionError):
        dataset.update("INSERT DATA { <http://x/> <http://p/> <http://o/> }")
    with pytest.raises(PermissionError):
        dataset.parse(data=b"@prefix ex: <http://example.org/> . ex:a ex:b ex:c .")


def test_graph_mutation_interfaces_refused(dataset: Dataset) -> None:
    graph = dataset.graph(G2)
    with pytest.raises(PermissionError):
        graph.add((URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o")))
    with pytest.raises(PermissionError):
        graph.remove((None, None, None))
    with pytest.raises(PermissionError):
        graph.addN(
            [
                (
                    URIRef(EX + "x"),
                    URIRef(EX + "p"),
                    URIRef(EX + "o"),
                    graph,
                )
            ]
        )
    with pytest.raises(PermissionError):
        graph.parse(
            data=b"@prefix ex: <http://example.org/> . ex:a ex:b ex:c .",
            format="ttl",
        )


def test_store_mutation_interfaces_refused(dataset: Dataset) -> None:
    graph = dataset.graph(G2)
    with pytest.raises(PermissionError):
        dataset.store.add((URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o")), graph)
    with pytest.raises(PermissionError):
        dataset.store.remove((None, None, None), graph)
    with pytest.raises(PermissionError):
        dataset.store.remove_graph(graph)


def test_read_interfaces_still_work(dataset: Dataset) -> None:
    assert len(list(dataset.quads())) == 8
    # default_union=False: triples() without a context reads the default
    # graph only, which holds the four TriG default-graph statements.
    assert len(list(dataset.triples((None, None, None)))) == 4
    assert len(list(dataset.contexts())) == 3
    assert len(dataset) == 8
    assert len(dataset.graph(G2)) == 2
    assert S20[:3] in dataset.graph(G2)
    assert len(list(iter(dataset))) == 8
    assert len(list(dataset.quads((None, None, None, G2)))) == 2


# ---------------------------------------------------------------------
# Local SELECT / ASK
# ---------------------------------------------------------------------
def test_select_over_union(dataset: Dataset) -> None:
    result = dataset.query(
        "PREFIX ex: <http://example.org/> "
        "SELECT ?g ?s WHERE { GRAPH ?g { ?s ?p ?o } } ORDER BY ?g ?s"
    )
    assert isinstance(result, Result)
    rows = [(row.g, row.s) for row in result]
    assert {graph for graph, _ in rows} == {G2, G3}
    assert len(rows) == 4


def test_select_default_graph(dataset: Dataset) -> None:
    result = dataset.query(
        "PREFIX ex: <http://example.org/> SELECT ?s WHERE { ?s ?p ?o } ORDER BY ?s"
    )
    assert len(list(result)) == 4


def test_ask(dataset: Dataset) -> None:
    true_result = dataset.query(
        "PREFIX ex: <http://example.org/> ASK { GRAPH ex:g2 { ?s ?p ?o } }"
    )
    assert bool(true_result) is True
    false_result = dataset.query(
        "PREFIX ex: <http://example.org/> ASK { GRAPH ex:nope { ?s ?p ?o } }"
    )
    assert bool(false_result) is False


@pytest.mark.parametrize(
    "text",
    [
        "PREFIX ex: <http://example.org/> SELECT ?s FROM ex:g2 WHERE { ?s ?p ?o }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s FROM NAMED ex:g2 WHERE { GRAPH ?g { ?s ?p ?o } }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { SERVICE <http://example.org/sparql> { ?s ?p ?o } }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { { SELECT ?s WHERE { SERVICE <http://x/> { ?s ?p ?o } } } }",
        "PREFIX ex: <http://example.org/> CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
        "PREFIX ex: <http://example.org/> DESCRIBE ?s WHERE { ?s ?p ?o }",
        "not a sparql query at all",
    ],
)
def test_query_rejects_forbidden_and_invalid(dataset: Dataset, text: str) -> None:
    with pytest.raises(ValueError):
        dataset.query(text)


def test_query_result_is_consistent_snapshot(dataset: Dataset) -> None:
    result = dataset.query(
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } } ORDER BY ?s"
    )
    dataset.replace_source("org-a", b"@prefix ex: <http://example.org/> .\n")
    assert sorted(row.s for row in result) == [
        URIRef(EX + "s20"),
        URIRef(EX + "s21"),
    ]


def test_quads_result_is_consistent_snapshot(dataset: Dataset) -> None:
    quads = dataset.quads((None, None, None, None))
    dataset.replace_source("org-a", b"@prefix ex: <http://example.org/> .\n")
    assert len(list(quads)) == 8


# ---------------------------------------------------------------------
# update_source
# ---------------------------------------------------------------------
def test_update_returns_none(dataset: Dataset) -> None:
    result = dataset.update_source(
        "org-a",
        "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }",
    )
    assert result is None


def test_delete_where_only_withdraws_named_source(
    dataset: Dataset, trig_bytes: bytes
) -> None:
    dataset.replace_source("org-b", trig_bytes)
    dataset.update_source(
        "org-a",
        "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }",
    )
    assert dataset.sources_for(S20) == {"org-b"}
    # org-a still asserts g3.
    s30 = (URIRef(EX + "s30"), URIRef(EX + "p30"), URIRef(EX + "o30"), G3)
    assert dataset.sources_for(s30) == {"org-a", "org-b"}
    # The quad remains visible because org-b still asserts it.
    assert S20 in set(dataset.quads())


def test_delete_where_default_graph(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a", "PREFIX ex: <http://example.org/> DELETE WHERE { ?s ?p ?o }"
    )
    assert dataset.sources_for(S00) == set()
    # Named graph quads untouched.
    assert dataset.sources_for(S20) == {"org-a"}


def test_modify_delete_only(dataset: Dataset) -> None:
    s21 = (URIRef(EX + "s21"), URIRef(EX + "p21"), URIRef(EX + "o21"), G2)
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        DELETE { GRAPH ex:g2 { ?s ?p ?o } }
        WHERE { GRAPH ex:g2 { ?s ?p ?o } FILTER(?s = ex:s20) }
        """,
    )
    assert dataset.sources_for(S20) == set()
    assert dataset.sources_for(s21) == {"org-a"}


def test_modify_insert_creates_new_source(dataset: Dataset) -> None:
    new_quad = (URIRef(EX + "new"), URIRef(EX + "p"), URIRef(EX + "o"), G4)
    dataset.update_source(
        "brand-new",
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g4 { ex:new ex:p ex:o } }
        WHERE { GRAPH ex:g2 { ?s ?p ?o } }
        """,
    )
    assert dataset.sources_for(new_quad) == {"brand-new"}
    assert G4 in {context.identifier for context in dataset.contexts()}


def test_modify_insert_default_graph(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        INSERT { ex:dg ex:p ex:o }
        WHERE { GRAPH ex:g2 { ?s ?p ?o } }
        """,
    )
    assert dataset.sources_for(
        (URIRef(EX + "dg"), URIRef(EX + "p"), URIRef(EX + "o"), None)
    ) == {"org-a"}


def test_modify_delete_and_insert_share_where(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        DELETE { GRAPH ?g { ?s ?p ?o } }
        INSERT { GRAPH ?g { ?s ex:moved ex:o } }
        WHERE { GRAPH ?g { ?s ?p ?o } FILTER(?g = ex:g2) }
        """,
    )
    assert dataset.sources_for(S20) == set()
    moved = (URIRef(EX + "s20"), URIRef(EX + "moved"), URIRef(EX + "o"), G2)
    assert dataset.sources_for(moved) == {"org-a"}


def test_same_quad_deleted_and_inserted_insert_wins(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        DELETE { GRAPH ?g { ?s ?p ?o } }
        INSERT { GRAPH ?g { ?s ?p ?o } }
        WHERE { GRAPH ?g { ?s ?p ?o } FILTER(?s = ex:s20) }
        """,
    )
    assert dataset.sources_for(S20) == {"org-a"}


def test_skips_unbound_template_terms(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ?g { ?s ex:q ?missing } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """,
    )
    assert all(p != URIRef(EX + "q") for s, p, o, g in dataset.quads())


def test_skips_unbound_graph_variable(dataset: Dataset) -> None:
    dataset.update_source(
        "org-a",
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ?h { ex:x ex:y ex:z } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """,
    )
    assert all(s != URIRef(EX + "x") for s, p, o, g in dataset.quads())


def test_where_matches_pre_update_union(dataset: Dataset, trig_bytes: bytes) -> None:
    dataset.replace_source("org-b", trig_bytes)
    # Delete g2 from org-a while matching against the union (both sources).
    dataset.update_source(
        "org-a",
        "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }",
    )
    # The quads survive because org-b still asserts them.
    assert len(list(dataset.quads((None, None, None, G2)))) == 2
    assert dataset.sources_for(S20) == {"org-b"}


def test_update_rejects_bnode_graph_binding(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.update_source(
            "org-a",
            """
            PREFIX ex: <http://example.org/>
            INSERT { GRAPH ?h { ex:x ex:y ex:z } }
            WHERE { BIND(BNODE() AS ?h) }
            """,
        )


def test_update_rejects_bad_name(dataset: Dataset) -> None:
    text = "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
    for bad in ["", None, 5]:
        with pytest.raises(ValueError):
            dataset.update_source(bad, text)  # type: ignore[arg-type]


def test_update_rejects_bad_text_type(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.update_source("org-a", b"PREFIX ex: <http://example.org/>")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        """
        PREFIX ex: <http://example.org/>
        WITH ex:g2 DELETE { ?s ?p ?o } WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { ?s ?p ?o } USING ex:g2 WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { ?s ?p ?o } USING NAMED ex:g2 WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g2 { ?s ?p ?o } }
        WHERE { SERVICE <http://x/> { ?s ?x ?y } }
        """,
        "PREFIX ex: <http://example.org/> INSERT DATA { GRAPH ex:g2 { ex:a ex:b ex:c } }",
        "PREFIX ex: <http://example.org/> DELETE DATA { GRAPH ex:g2 { ex:a ex:b ex:c } }",
        "PREFIX ex: <http://example.org/> LOAD <http://example.org/x>",
        "PREFIX ex: <http://example.org/> CLEAR GRAPH ex:g2",
        "PREFIX ex: <http://example.org/> DROP GRAPH ex:g2",
        "PREFIX ex: <http://example.org/> CREATE GRAPH ex:g9",
        "PREFIX ex: <http://example.org/> ADD DEFAULT TO ex:g2",
        "PREFIX ex: <http://example.org/> MOVE ex:g2 TO ex:g3",
        "PREFIX ex: <http://example.org/> COPY ex:g2 TO ex:g3",
        "INSERT DATA { this is not valid",
        # More than one statement.
        "PREFIX ex: <http://example.org/> "
        "DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } } ; "
        "INSERT DATA { GRAPH ex:g2 { ex:a ex:b ex:c } }",
        # No WHERE clause.
        "PREFIX ex: <http://example.org/> DELETE { GRAPH ex:g2 { ex:a ex:b ex:c } }",
    ],
)
def test_update_rejects_forbidden_and_invalid(dataset: Dataset, text: str) -> None:
    with pytest.raises(ValueError):
        dataset.update_source("org-a", text)


def test_failed_update_is_atomic(dataset: Dataset) -> None:
    before = set(dataset.quads())
    with pytest.raises(ValueError):
        dataset.update_source(
            "org-a",
            """
            PREFIX ex: <http://example.org/>
            INSERT { GRAPH ex:g2 { ?s ?p ?o } }
            WHERE { SERVICE <http://x/> { ?s ?p ?o } }
            """,
        )
    assert set(dataset.quads()) == before
    assert dataset.sources_for(S20) == {"org-a"}


# ---------------------------------------------------------------------
# Scoped views keep working on a tracked dataset
# ---------------------------------------------------------------------
def test_scoped_view_on_tracked_dataset(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    rows = list(
        view.query(
            "PREFIX ex: <http://example.org/> SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
        )
    )
    assert len(rows) == 2
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g2 { ex:scoped ex:p ex:o } }"
    )
    assert (
        URIRef(EX + "scoped"),
        URIRef(EX + "p"),
        URIRef(EX + "o"),
    ) in dataset.graph(G2)


# ---------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------
def test_concurrent_calls_are_serialised(dataset: Dataset) -> None:
    errors: List[Exception] = []

    def writer(worker_id: int) -> None:
        try:
            for j in range(25):
                dataset.update_source(
                    f"w{worker_id}",
                    "PREFIX ex: <http://example.org/> "
                    f"INSERT {{ GRAPH ex:g2 {{ ex:w{worker_id}_{j} ex:p ex:o }} }} "
                    "WHERE { GRAPH ex:g2 { ?s ?p ?o } }",
                )
        except Exception as error:  # pragma: no cover - failure reporting
            errors.append(error)

    def reader() -> None:
        try:
            for _ in range(60):
                list(
                    dataset.query(
                        "PREFIX ex: <http://example.org/> "
                        "SELECT ?s WHERE { GRAPH ?g { ?s ?p ?o } }"
                    )
                )
                for quad in dataset.quads():
                    assert dataset.sources_for(quad)
        except Exception as error:  # pragma: no cover - failure reporting
            errors.append(error)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    threads += [threading.Thread(target=reader) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    subjects: Set = set()
    for worker_id in range(4):
        for j in range(25):
            subjects.add(URIRef(EX + f"w{worker_id}_{j}"))
    seen = {
        s for s, p, o, g in dataset.quads() if g == G2 and str(s).startswith(EX + "w")
    }
    assert seen == subjects


# ---------------------------------------------------------------------
# Pickling
# ---------------------------------------------------------------------
def test_pickle_roundtrip(dataset: Dataset, trig_bytes: bytes) -> None:
    dataset.replace_source(
        "org-b",
        b"@prefix ex: <http://example.org/> . ex:g4 { ex:z ex:q ex:r }",
    )
    restored = pickle.loads(pickle.dumps(dataset))
    assert restored.track_sources is True
    assert set(map(str, restored.quads())) == set(map(str, dataset.quads()))
    assert restored.sources_for(S20) == {"org-a"}
    # The guard is rebuilt.
    with pytest.raises(PermissionError):
        restored.add((URIRef(EX + "x"), URIRef(EX + "p"), URIRef(EX + "o")))
    # Write entry points keep working.
    restored.replace_source("org-b", b"@prefix ex: <http://example.org/> .\n")
    assert (
        restored.sources_for((URIRef(EX + "z"), URIRef(EX + "q"), URIRef(EX + "r"), G4))
        == set()
    )
    # Untracked datasets still pickle in the old way.
    plain = Dataset()
    plain.parse(data=trig_bytes, format="trig")
    plain_restored = pickle.loads(pickle.dumps(plain))
    assert plain_restored.track_sources is False
    assert len(list(plain_restored.quads())) == 8
