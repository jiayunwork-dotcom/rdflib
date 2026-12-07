"""Tests for :meth:`rdflib.graph.Dataset.scoped` scoped dataset views."""

from __future__ import annotations

import threading
from typing import List

import pytest

from rdflib.graph import DATASET_DEFAULT_GRAPH_ID, Dataset
from rdflib.plugins.sparql.scoped import ScopedDatasetView
from rdflib.query import Result
from rdflib.term import BNode, Literal, URIRef
from test.data import TEST_DATA_DIR

EX = "http://example.org/"
G2 = URIRef(EX + "g2")
G3 = URIRef(EX + "g3")
G4 = URIRef(EX + "g4")
GX = URIRef(EX + "gX")

MORE_QUADS = TEST_DATA_DIR / "variants" / "more_quads.trig"


@pytest.fixture
def dataset() -> Dataset:
    ds = Dataset()
    ds.parse(source=MORE_QUADS, format="trig")
    return ds


@pytest.fixture
def union_dataset() -> Dataset:
    ds = Dataset(default_union=True)
    ds.parse(source=MORE_QUADS, format="trig")
    return ds


# ---------------------------------------------------------------------
# Construction
# ---------------------------------------------------------------------
def test_scoped_returns_view(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    assert isinstance(view, ScopedDatasetView)
    assert view.graph_ids == (G2, G3)


def test_scoped_accepts_tuple_and_empty(dataset: Dataset) -> None:
    assert dataset.scoped((G2,)).graph_ids == (G2,)
    assert dataset.scoped([]).graph_ids == ()
    assert dataset.scoped(()).graph_ids == ()


def test_scoped_copies_identifier_list(dataset: Dataset) -> None:
    ids: List[URIRef] = [G2]
    view = dataset.scoped(ids)
    ids.append(G3)
    ids[0] = G4
    assert view.graph_ids == (G2,)


def test_scoped_rejects_non_sequence(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.scoped({G2})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        dataset.scoped(G2)  # type: ignore[arg-type]


def test_scoped_rejects_non_uriref(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.scoped([BNode("x")])  # type: ignore[list-item]
    with pytest.raises(ValueError):
        dataset.scoped([Literal("g2")])  # type: ignore[list-item]


def test_scoped_rejects_default_graph_id(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.scoped([DATASET_DEFAULT_GRAPH_ID])


def test_scoped_rejects_duplicates(dataset: Dataset) -> None:
    with pytest.raises(ValueError):
        dataset.scoped([G2, G2])


def test_scoped_rejects_non_memory_store() -> None:
    from rdflib.plugins.stores.sparqlstore import SPARQLUpdateStore

    ds = Dataset(store=SPARQLUpdateStore())
    with pytest.raises(ValueError):
        ds.scoped([G2])


# ---------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------
def test_query_graph_variable_only_matches_scoped_graphs(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    result = view.query(
        "PREFIX ex: <http://example.org/> "
        "SELECT ?g ?s WHERE { GRAPH ?g { ?s ?p ?o } } ORDER BY ?g ?s"
    )
    assert isinstance(result, Result)
    rows = [(row.g, row.s) for row in result]
    assert {graph for graph, _ in rows} == {G2, G3}
    assert len(rows) == 4


def test_query_fixed_graph_in_scope(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    result = view.query(
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } } ORDER BY ?s"
    )
    assert [row.s for row in result] == [
        URIRef(EX + "s20"),
        URIRef(EX + "s21"),
    ]


def test_query_fixed_graph_outside_scope_matches_nothing(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    result = view.query(
        "PREFIX ex: <http://example.org/> SELECT ?s WHERE { GRAPH ex:g3 { ?s ?p ?o } }"
    )
    assert list(result) == []


def test_query_default_graph_is_always_empty(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    result = view.query("PREFIX ex: <http://example.org/> SELECT ?s WHERE { ?s ?p ?o }")
    assert list(result) == []


def test_query_default_graph_empty_with_default_union(union_dataset: Dataset) -> None:
    view = union_dataset.scoped([G2])
    result = view.query("PREFIX ex: <http://example.org/> SELECT ?s WHERE { ?s ?p ?o }")
    assert list(result) == []
    result = view.query(
        "PREFIX ex: <http://example.org/> SELECT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"
    )
    assert {row.g for row in result} == {G2}


def test_query_ask(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    true_result = view.query(
        "PREFIX ex: <http://example.org/> ASK { GRAPH ex:g2 { ?s ?p ?o } }"
    )
    assert bool(true_result) is True
    assert list(true_result) == [True]
    false_result = view.query(
        "PREFIX ex: <http://example.org/> ASK { GRAPH ex:g3 { ?s ?p ?o } }"
    )
    assert bool(false_result) is False


def test_query_empty_scope(dataset: Dataset) -> None:
    result = dataset.scoped([]).query(
        "PREFIX ex: <http://example.org/> SELECT ?g ?s WHERE { GRAPH ?g { ?s ?p ?o } }"
    )
    assert list(result) == []


def test_query_result_is_consistent_snapshot(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    result = view.query(
        "PREFIX ex: <http://example.org/> SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
    )
    # Mutate the live dataset after the call returned; iterating the
    # materialised result still sees the data from call time.
    dataset.get_context(G2).remove((None, None, None))
    assert sorted(row.s for row in result) == [
        URIRef(EX + "s20"),
        URIRef(EX + "s21"),
    ]


def test_query_result_reiterable(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    result = view.query(
        "PREFIX ex: <http://example.org/> SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
    )
    assert len(list(result)) == 2
    assert len(list(result)) == 2


@pytest.mark.parametrize(
    "text",
    [
        "PREFIX ex: <http://example.org/> SELECT ?s FROM ex:g2 WHERE { ?s ?p ?o }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s FROM NAMED ex:g2 WHERE { GRAPH ?g { ?s ?p ?o } }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { SERVICE <http://example.org/sparql> { ?s ?p ?o } }",
        "PREFIX ex: <http://example.org/> "
        "SELECT ?s WHERE { "
        "{ SELECT ?s WHERE { SERVICE <http://x/> { ?s ?p ?o } } } }",
        "PREFIX ex: <http://example.org/> CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }",
        "PREFIX ex: <http://example.org/> DESCRIBE ?s WHERE { ?s ?p ?o }",
        "not a sparql query at all",
    ],
)
def test_query_rejects_forbidden_and_invalid(dataset: Dataset, text: str) -> None:
    with pytest.raises(ValueError):
        dataset.scoped([G2]).query(text)


# ---------------------------------------------------------------------
# Updates: INSERT DATA / DELETE DATA
# ---------------------------------------------------------------------
def test_insert_data_into_scoped_graph(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g2 { ex:ins ex:p ex:o } }"
    )
    assert (
        URIRef(EX + "ins"),
        URIRef(EX + "p"),
        URIRef(EX + "o"),
    ) in dataset.get_context(G2)


def test_insert_data_creates_missing_in_scope_graph(dataset: Dataset) -> None:
    view = dataset.scoped([G4])
    assert G4 not in {context.identifier for context in dataset.contexts()}
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g4 { ex:a ex:b ex:c } }"
    )
    assert G4 in {context.identifier for context in dataset.contexts()}
    assert list(dataset.get_context(G4)) == [
        (URIRef(EX + "a"), URIRef(EX + "b"), URIRef(EX + "c"))
    ]


def test_insert_data_default_graph_rejected(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    before = list(dataset.default_context)
    with pytest.raises(PermissionError):
        view.update("PREFIX ex: <http://example.org/> INSERT DATA { ex:z ex:z ex:z }")
    assert list(dataset.default_context) == before


def test_insert_data_out_of_scope_rejected(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    with pytest.raises(PermissionError):
        view.update(
            "PREFIX ex: <http://example.org/> "
            "INSERT DATA { GRAPH ex:gX { ex:z ex:z ex:z } }"
        )
    assert GX not in {context.identifier for context in dataset.contexts()}


def test_delete_data_removes_scoped_triple(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        "PREFIX ex: <http://example.org/> "
        "DELETE DATA { GRAPH ex:g2 { ex:s20 ex:p20 ex:o20 } }"
    )
    remaining = list(dataset.get_context(G2))
    assert (
        URIRef(EX + "s20"),
        URIRef(EX + "p20"),
        URIRef(EX + "o20"),
    ) not in remaining
    assert len(remaining) == 1


def test_delete_data_missing_triple_still_checks_graph(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    # In-scope graph, missing triple: no-op success.
    view.update(
        "PREFIX ex: <http://example.org/> "
        "DELETE DATA { GRAPH ex:g2 { ex:nope ex:nope ex:nope } }"
    )
    # Out-of-scope graph: rejected even though the triple does not exist.
    with pytest.raises(PermissionError):
        view.update(
            "PREFIX ex: <http://example.org/> "
            "DELETE DATA { GRAPH ex:gX { ex:nope ex:nope ex:nope } }"
        )
    with pytest.raises(PermissionError):
        view.update(
            "PREFIX ex: <http://example.org/> DELETE DATA { ex:nope ex:nope ex:nope }"
        )


# ---------------------------------------------------------------------
# Updates: WHERE-based Modify and DELETE WHERE
# ---------------------------------------------------------------------
def test_modify_insert_where_graph_variable(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ?g { ?s ex:copied ex:o } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """
    )
    for graph, prefix in ((G2, "s2"), (G3, "s3")):
        subjects = {
            s for s, p, o in dataset.get_context(graph) if p == URIRef(EX + "copied")
        }
        assert subjects == {URIRef(EX + prefix + "0"), URIRef(EX + prefix + "1")}
    assert GX not in {context.identifier for context in dataset.contexts()}


def test_modify_where_over_default_graph_matches_nothing(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g2 { ?s ex:new ex:o } }
        WHERE { ?s ?p ?o }
        """
    )
    assert all(p != URIRef(EX + "new") for s, p, o in dataset.get_context(G2))


def test_modify_delete_and_insert_share_where(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        DELETE { GRAPH ?g { ?s ?p ?o } }
        INSERT { GRAPH ?g { ?s ex:moved ex:o } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """
    )
    assert {p for s, p, o in dataset.get_context(G2)} == {URIRef(EX + "moved")}


def test_modify_skips_unbound_triple_terms(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ?g { ?s ex:q ?missing } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """
    )
    for graph in (G2, G3):
        assert all(p != URIRef(EX + "q") for s, p, o in dataset.get_context(graph))


def test_modify_skips_unbound_graph_variable(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    # ?h is never bound, so the template never writes and no error is raised.
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ?h { ex:x ex:y ex:z } }
        WHERE { GRAPH ?g { ?s ?p ?o } }
        """
    )
    assert (
        URIRef(EX + "x"),
        URIRef(EX + "y"),
        URIRef(EX + "z"),
    ) not in dataset.get_context(G2)


def test_modify_rejects_non_uriref_graph_binding(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            INSERT { GRAPH ?h { ex:x ex:y ex:z } }
            WHERE { BIND(BNODE() AS ?h) }
            """
        )


def test_modify_rejects_out_of_scope_graph_binding(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            INSERT { GRAPH ?h { ex:a ex:b ex:c } }
            WHERE { VALUES ?h { ex:gX } }
            """
        )
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            DELETE { GRAPH ?h { ex:a ex:b ex:c } }
            WHERE { VALUES ?h { ex:gX } }
            """
        )


def test_delete_where_scoped(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
    )
    assert list(dataset.get_context(G2)) == []
    assert len(list(dataset.get_context(G3))) == 2
    with pytest.raises(PermissionError):
        view.update(
            "PREFIX ex: <http://example.org/> DELETE WHERE { GRAPH ex:gX { ?s ?p ?o } }"
        )
    with pytest.raises(PermissionError):
        view.update("PREFIX ex: <http://example.org/> DELETE WHERE { ?s ?p ?o }")


def test_modify_template_without_graph_block_rejected(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            INSERT { ?s ex:p ex:o }
            WHERE { GRAPH ex:g2 { ?s ?x ?y } }
            """
        )
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            DELETE { ?s ex:p ex:o }
            WHERE { GRAPH ex:g2 { ?s ?x ?y } }
            """
        )


# ---------------------------------------------------------------------
# Batch semantics
# ---------------------------------------------------------------------
def test_batch_statements_apply_in_lexical_order(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    triple = (URIRef(EX + "seq"), URIRef(EX + "p"), URIRef(EX + "o"))
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT DATA { GRAPH ex:g2 { ex:seq ex:p ex:o } } ;
        DELETE DATA { GRAPH ex:g2 { ex:seq ex:p ex:o } }
        """
    )
    assert triple not in dataset.get_context(G2)
    view.update(
        """
        PREFIX ex: <http://example.org/>
        DELETE DATA { GRAPH ex:g2 { ex:seq ex:p ex:o } } ;
        INSERT DATA { GRAPH ex:g2 { ex:seq ex:p ex:o } }
        """
    )
    assert triple in dataset.get_context(G2)


def test_batch_later_statement_sees_earlier_effects(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT DATA { GRAPH ex:g2 { ex:chain ex:p ex:v1 } } ;
        INSERT { GRAPH ex:g2 { ?s ex:copied ?o } }
        WHERE { GRAPH ex:g2 { ?s ex:p ?o } }
        """
    )
    assert (
        URIRef(EX + "chain"),
        URIRef(EX + "copied"),
        URIRef(EX + "v1"),
    ) in dataset.get_context(G2)


def test_failed_batch_is_atomic(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    snapshot = sorted(dataset.quads((None, None, None, None)))
    with pytest.raises(PermissionError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            INSERT DATA { GRAPH ex:g2 { ex:first ex:p ex:o } } ;
            INSERT DATA { GRAPH ex:gX { ex:second ex:p ex:o } }
            """
        )
    assert sorted(dataset.quads((None, None, None, None))) == snapshot
    with pytest.raises(ValueError):
        view.update(
            """
            PREFIX ex: <http://example.org/>
            INSERT DATA { GRAPH ex:g2 { ex:first ex:p ex:o } } ;
            CLEAR GRAPH ex:g2
            """
        )
    assert sorted(dataset.quads((None, None, None, None))) == snapshot


def test_update_returns_none(dataset: Dataset) -> None:
    result = dataset.scoped([G2]).update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g2 { ex:r ex:p ex:o } }"
    )
    assert result is None


@pytest.mark.parametrize(
    "text",
    [
        """
        PREFIX ex: <http://example.org/>
        WITH ex:g2 INSERT { ?s ex:p ex:o } WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { ?s ex:p ex:o } USING ex:g2 WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { ?s ex:p ex:o } USING NAMED ex:g2 WHERE { ?s ?x ?y }
        """,
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g2 { ?s ex:p ex:o } }
        WHERE { SERVICE <http://x/> { ?s ?x ?y } }
        """,
        "PREFIX ex: <http://example.org/> LOAD <http://example.org/x>",
        "PREFIX ex: <http://example.org/> CLEAR GRAPH ex:g2",
        "PREFIX ex: <http://example.org/> DROP GRAPH ex:g2",
        "PREFIX ex: <http://example.org/> CREATE GRAPH ex:g9",
        "PREFIX ex: <http://example.org/> ADD DEFAULT TO ex:g2",
        "PREFIX ex: <http://example.org/> MOVE ex:g2 TO ex:g3",
        "PREFIX ex: <http://example.org/> COPY ex:g2 TO ex:g3",
        "INSERT DATA { this is not valid",
    ],
)
def test_update_rejects_forbidden_and_invalid(dataset: Dataset, text: str) -> None:
    with pytest.raises(ValueError):
        dataset.scoped([G2]).update(text)


# ---------------------------------------------------------------------
# Concurrency and coexistence with direct dataset access
# ---------------------------------------------------------------------
def test_concurrent_view_calls_are_serialised(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    errors: List[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for j in range(25):
                view.update(
                    "PREFIX ex: <http://example.org/> "
                    f"INSERT DATA {{ GRAPH ex:g2 {{ ex:w{worker_id}_{j} ex:p ex:o }} }}"
                )
                rows = list(
                    view.query(
                        "PREFIX ex: <http://example.org/> "
                        "SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
                    )
                )
                assert len(rows) >= 2
        except Exception as error:  # pragma: no cover - failure reporting
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    triples = set(dataset.get_context(G2))
    for worker_id in range(8):
        for j in range(25):
            assert (
                URIRef(EX + f"w{worker_id}_{j}"),
                URIRef(EX + "p"),
                URIRef(EX + "o"),
            ) in triples


def test_direct_dataset_access_still_works(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    dataset.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:gX { ex:direct ex:p ex:o } }"
    )
    assert GX in {context.identifier for context in dataset.contexts()}
    result = view.query(
        "PREFIX ex: <http://example.org/> SELECT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"
    )
    assert {row.g for row in result} == {G2}


def test_bnode_terms_preserved_through_update(dataset: Dataset) -> None:
    view = dataset.scoped([G2, G3])
    dataset.get_context(G2).add(
        (URIRef(EX + "bsub"), URIRef(EX + "bp"), BNode("stable1"))
    )
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g3 { ?s ?p ?o } }
        WHERE { GRAPH ex:g2 { ?s ?p ?o } }
        """
    )
    copied = [
        triple for triple in dataset.get_context(G3) if triple[0] == URIRef(EX + "bsub")
    ]
    assert copied == [(URIRef(EX + "bsub"), URIRef(EX + "bp"), BNode("stable1"))]


def test_template_bnodes_reminted_per_solution(dataset: Dataset) -> None:
    view = dataset.scoped([G2])
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT { GRAPH ex:g2 { ?s ex:bnode _:newb } }
        WHERE { GRAPH ex:g2 { ?s ?p ?o } }
        """
    )
    bnode_values = {
        o for s, p, o in dataset.get_context(G2) if p == URIRef(EX + "bnode")
    }
    assert len(bnode_values) == 2
    assert all(isinstance(value, BNode) for value in bnode_values)


def test_union_dataset_update_enforces_scope(union_dataset: Dataset) -> None:
    view = union_dataset.scoped([G2])
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g2 { ex:u ex:p ex:o } }"
    )
    assert (
        URIRef(EX + "u"),
        URIRef(EX + "p"),
        URIRef(EX + "o"),
    ) in union_dataset.get_context(G2)
    with pytest.raises(PermissionError):
        view.update(
            "PREFIX ex: <http://example.org/> "
            "INSERT DATA { GRAPH ex:gX { ex:u ex:p ex:o } }"
        )


def test_scoped_view_on_fresh_dataset() -> None:
    ds = Dataset()
    view: ScopedDatasetView = ds.scoped([G4])
    assert (
        list(
            view.query(
                "PREFIX ex: <http://example.org/> "
                "SELECT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"
            )
        )
        == []
    )
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:g4 { ex:a ex:b ex:c } }"
    )
    assert G4 in {context.identifier for context in ds.contexts()}
    rows = list(
        view.query(
            "PREFIX ex: <http://example.org/> "
            "SELECT ?s WHERE { GRAPH ex:g4 { ?s ?p ?o } }"
        )
    )
    assert len(rows) == 1


def test_multiple_views_share_dataset_lock(dataset: Dataset) -> None:
    view_a = dataset.scoped([G3])
    view_b = dataset.scoped([G2, G3])
    assert dataset._scoped_view_lock is view_a._dataset._scoped_view_lock
    assert view_b._dataset._scoped_view_lock is dataset._scoped_view_lock
    # Both views remain independently scoped.
    assert view_a.graph_ids == (G3,)
    assert view_b.graph_ids == (G2, G3)
