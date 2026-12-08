"""
Tests for backing up and restoring an in-memory Dataset as TriG with
``preserve_empty_graphs=True``.

Usage of the feature:

.. code-block:: python

    from rdflib import Dataset

    ds = Dataset()
    # ... fill ds, possibly including empty named graphs ...

    # backup: serialize to a string, keeping empty named graphs
    backup_text = ds.serialize(format="trig", preserve_empty_graphs=True)

    # restore: parse the string back into a (new or existing) Dataset
    restored = Dataset()
    restored.parse(data=backup_text, format="trig", preserve_empty_graphs=True)
"""

import io

import pytest

import rdflib
from rdflib import Dataset, URIRef
from rdflib.store import Store

EX = "http://example.org/"
EXS = "http://example.org/schema#"


def _catalog(ds):
    return sorted(str(c.identifier) for c in ds.graphs())


def _uri_triples(graph):
    """The triples of a graph that contain no blank nodes."""
    return set(t for t in graph if not any(isinstance(n, rdflib.BNode) for n in t))


class _DummyStore(Store):
    """A graph-aware store that is not the default Memory store."""

    context_aware = True
    graph_aware = True


def _make_dataset():
    ds = Dataset()
    b = rdflib.BNode()
    ds.default_context.add((b, URIRef(EX + "p"), URIRef(EX + "default-o")))
    ds.default_context.add((URIRef(EX + "a"), URIRef(EX + "b"), URIRef(EX + "c")))
    g1 = ds.graph(URIRef(EX + "g1"))
    # the same blank node as in the default graph
    g1.add((b, URIRef(EX + "p"), URIRef(EX + "g1-o")))
    g1.add((URIRef(EX + "x"), URIRef(EX + "y"), URIRef(EX + "z")))
    ds.graph(URIRef(EX + "empty1"))
    ds.graph(URIRef(EX + "empty2"))
    return ds


def test_serialize_returns_str_with_empty_graph_blocks():
    ds = _make_dataset()
    text = ds.serialize(format="trig", preserve_empty_graphs=True)
    assert isinstance(text, str)
    # every empty named graph gets an explicit empty graph block
    assert "empty1" in text
    assert "empty2" in text
    assert "{\n}" in text
    # the default graph is still written as the default graph
    assert "{" in text
    ds2 = Dataset()
    ds2.parse(data=text, format="trig", preserve_empty_graphs=True)
    assert _catalog(ds) == _catalog(ds2)


def test_serialize_empty_default_graph_writes_no_block():
    ds = Dataset()
    ds.graph(URIRef(EX + "empty"))
    text = ds.serialize(format="trig", preserve_empty_graphs=True)
    # only the empty named graph block, no stray block for the default graph
    assert text.count("{") == 1
    ds2 = Dataset()
    ds2.parse(data=text, format="trig", preserve_empty_graphs=True)
    assert _catalog(ds) == _catalog(ds2)


def test_serialize_fresh_dataset():
    ds = Dataset()
    text = ds.serialize(format="trig", preserve_empty_graphs=True)
    ds2 = Dataset()
    ds2.parse(data=text, format="trig", preserve_empty_graphs=True)
    assert _catalog(ds2) == ["urn:x-rdflib:default"]


def test_roundtrip_preserves_catalog_triples_and_bnode_relations():
    ds = _make_dataset()
    backup = ds.serialize(format="trig", preserve_empty_graphs=True)

    ds2 = Dataset()
    ds2.parse(data=backup, format="trig", preserve_empty_graphs=True)

    # the named graph catalog is identical
    assert _catalog(ds) == _catalog(ds2)
    # per-graph triples (blank nodes may be renamed, so compare URI triples)
    assert _uri_triples(ds.default_context) == _uri_triples(ds2.default_context)
    assert _uri_triples(ds.get_context(URIRef(EX + "g1"))) == _uri_triples(
        ds2.get_context(URIRef(EX + "g1"))
    )
    # blank node equality across graphs is preserved within the new dataset
    (b_default,) = [t[0] for t in ds2.default_context if isinstance(t[0], rdflib.BNode)]
    (b_g1,) = [
        t[0]
        for t in ds2.get_context(URIRef(EX + "g1"))
        if isinstance(t[0], rdflib.BNode)
    ]
    assert b_default == b_g1


def test_roundtrip_bnode_named_graphs():
    ds = Dataset()
    bg = ds.graph(rdflib.BNode())
    bg.add((URIRef(EX + "s"), URIRef(EX + "p"), URIRef(EX + "o")))
    ds.graph(rdflib.BNode())  # empty blank-node-named graph
    text = ds.serialize(format="trig", preserve_empty_graphs=True)
    ds2 = Dataset()
    ds2.parse(data=text, format="trig", preserve_empty_graphs=True)
    bnode_graphs = [c for c in ds2.graphs() if isinstance(c.identifier, rdflib.BNode)]
    assert len(bnode_graphs) == 2
    triples = [set(c) for c in bnode_graphs]
    assert set() in triples
    assert {(URIRef(EX + "s"), URIRef(EX + "p"), URIRef(EX + "o"))} in triples


def test_parse_returns_default_graph():
    ds = Dataset()
    result = ds.parse(data="<%sg> { }" % EX, format="trig", preserve_empty_graphs=True)
    assert result is ds.default_context


def test_parse_empty_graph_appears_in_graphs():
    ds = Dataset()
    ds.parse(data="<%sg> { }" % EX, format="trig", preserve_empty_graphs=True)
    assert URIRef(EX + "g") in [c.identifier for c in ds.graphs()]
    assert len(ds.get_context(URIRef(EX + "g"))) == 0


def test_parse_merges_into_existing_dataset():
    ds = Dataset()
    g = ds.graph(URIRef(EX + "g"))
    g.add((URIRef(EX + "old"), URIRef(EX + "p"), URIRef(EX + "o")))
    ds.parse(
        data="<%sg> { <%snew> <%sp> <%so> . }\n<%sg> { }" % (EX, EX, EX, EX, EX),
        format="trig",
        preserve_empty_graphs=True,
    )
    # existing triples are kept; an empty block does not clear the graph
    assert (URIRef(EX + "old"), URIRef(EX + "p"), URIRef(EX + "o")) in g
    assert (URIRef(EX + "new"), URIRef(EX + "p"), URIRef(EX + "o")) in g
    assert len(g) == 2


def test_parse_repeated_graph_name_is_same_graph():
    ds = Dataset()
    ds.parse(
        data=(
            "<%sg> { <%ss1> <%sp> <%so1> . }\n"
            "<%sg> { <%ss2> <%sp> <%so2> . }\n" % ((EX,) * 8)
        ),
        format="trig",
        preserve_empty_graphs=True,
    )
    assert URIRef(EX + "g") in [c.identifier for c in ds.graphs()]
    assert len(ds.get_context(URIRef(EX + "g"))) == 2


def test_parse_graph_obtained_before_sees_new_triples():
    ds = Dataset()
    g = ds.graph(URIRef(EX + "g"))  # obtained before the parse call
    ds.parse(
        data="<%sg> { <%ss> <%sp> <%so> . }" % ((EX,) * 4),
        format="trig",
        preserve_empty_graphs=True,
    )
    assert (URIRef(EX + "s"), URIRef(EX + "p"), URIRef(EX + "o")) in g


def test_parse_document_prefix_bindings():
    ds = Dataset()
    ds.parse(
        data="@prefix ex: <%s> .\nex:g { ex:s ex:p ex:o . }" % EX,
        format="trig",
        preserve_empty_graphs=True,
    )
    assert URIRef(EX) in dict(ds.namespaces()).values()
    assert dict(ds.namespaces()).get("ex") == URIRef(EX)


def test_parse_bnode_label_shared_across_graphs_in_document():
    ds = Dataset()
    ds.parse(
        data=("_:b1 <%sp> <%sx> .\n" "<%sg> { _:b1 <%sp> <%sy> . }" % ((EX,) * 5)),
        format="trig",
        preserve_empty_graphs=True,
    )
    (b_default,) = [t[0] for t in ds.default_context if isinstance(t[0], rdflib.BNode)]
    (b_named,) = [
        t[0] for t in ds.get_context(URIRef(EX + "g")) if isinstance(t[0], rdflib.BNode)
    ]
    assert b_default == b_named


def test_parse_reimport_gives_independent_bnodes():
    doc = "_:b1 <%sp> <%sx> ." % (EX, EX)
    ds = Dataset()
    ds.parse(data=doc, format="trig", preserve_empty_graphs=True)
    ds.parse(data=doc, format="trig", preserve_empty_graphs=True)
    bnodes = set(t[0] for t in ds.default_context)
    assert len(bnodes) == 2
    assert len(ds.default_context) == 2


def test_parse_accepts_utf8_bytes():
    ds = Dataset()
    doc = '<%sg> { <%ss> <%sp> "héllo" . }\n<%sempty> { }' % ((EX,) * 4)
    ds.parse(data=doc.encode("utf-8"), format="trig", preserve_empty_graphs=True)
    assert URIRef(EX + "empty") in [c.identifier for c in ds.graphs()]
    assert len(ds.get_context(URIRef(EX + "g"))) == 1


def test_parse_invalid_utf8_raises_valueerror():
    ds = Dataset()
    ds.graph(URIRef(EX + "g"))
    before = _catalog(ds)
    with pytest.raises(ValueError):
        ds.parse(data=b"\xff\xfe", format="trig", preserve_empty_graphs=True)
    assert _catalog(ds) == before


def test_parse_syntax_error_raises_valueerror_and_changes_nothing():
    ds = Dataset()
    ds.bind("ex", EX)
    g = ds.graph(URIRef(EX + "g"))
    g.add((URIRef(EX + "old"), URIRef(EX + "p"), URIRef(EX + "o")))
    ds.default_context.add((URIRef(EX + "d"), URIRef(EX + "p"), URIRef(EX + "o")))
    before_graphs = _catalog(ds)
    before_namespaces = sorted(ds.namespaces())
    before_default = set(ds.default_context)
    before_g = set(g)

    bad = (
        "@prefix ex: <%s> .\n"
        "ex:g { ex:new ex:p ex:o . }\n"
        "ex:empty { }\n"
        "ex:other { ex:s ex:p ex:o . }\n"
        "this is not valid {{{" % EX
    )
    with pytest.raises(ValueError):
        ds.parse(data=bad, format="trig", preserve_empty_graphs=True)

    # the graph catalog is unchanged
    assert _catalog(ds) == before_graphs
    # triples visible through a Graph obtained before the call are unchanged
    assert set(g) == before_g
    # the default graph is unchanged
    assert set(ds.default_context) == before_default
    # namespace bindings are unchanged
    assert sorted(ds.namespaces()) == before_namespaces


def test_parse_failure_leaves_second_attempt_possible():
    ds = Dataset()
    with pytest.raises(ValueError):
        ds.parse(data="not valid", format="trig", preserve_empty_graphs=True)
    ds.parse(data="<%sg> { }" % EX, format="trig", preserve_empty_graphs=True)
    assert URIRef(EX + "g") in [c.identifier for c in ds.graphs()]


def test_serialize_unsupported_usages_raise_valueerror():
    ds = _make_dataset()
    with pytest.raises(ValueError):
        ds.serialize("/tmp/backup.trig", format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.serialize(format="trig", encoding="utf-8", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.serialize(format="turtle", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.serialize(format="nquads", preserve_empty_graphs=True)


def test_parse_unsupported_usages_raise_valueerror():
    ds = Dataset()
    with pytest.raises(ValueError):
        ds.parse(data="<> <> <>.", format="turtle", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(source="x", format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(location="x", format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(file=io.StringIO(""), format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(
            data="",
            publicID="http://example.org/",
            format="trig",
            preserve_empty_graphs=True,
        )
    with pytest.raises(ValueError):
        ds.parse(format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(data=42, format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(data="", format="trig", preserve_empty_graphs=True, bogus_arg=1)


def test_non_memory_store_raises_valueerror():
    ds = Dataset(store=_DummyStore())
    with pytest.raises(ValueError):
        ds.serialize(format="trig", preserve_empty_graphs=True)
    with pytest.raises(ValueError):
        ds.parse(data="", format="trig", preserve_empty_graphs=True)


def test_flag_omitted_or_false_keeps_old_behaviour():
    # serializing without the flag (or with False) drops empty named graphs
    for kwargs in ({}, {"preserve_empty_graphs": False}):
        ds = Dataset()
        ds.graph(URIRef(EX + "empty"))
        ds.get_context(URIRef(EX + "g")).add(
            (URIRef(EX + "s"), URIRef(EX + "p"), URIRef(EX + "o"))
        )
        text = ds.serialize(format="trig", **kwargs)
        assert "empty" not in text

        # and parsing is not atomic: a syntax error raises SyntaxError and
        # the triples read so far stay in the dataset
        ds2 = Dataset()
        with pytest.raises(SyntaxError):
            ds2.parse(
                data=(
                    "<%sg> { <%ss> <%sp> <%so> . }\n"
                    "this is not valid {{{" % ((EX,) * 4)
                ),
                format="trig",
                **kwargs,
            )
        assert len(ds2) == 1
