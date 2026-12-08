from __future__ import annotations

import copy
from typing import Any, Dict, MutableSequence

from rdflib.graph import ConjunctiveGraph, Dataset, Graph
from rdflib.parser import InputSource, Parser, StringInputSource
from rdflib.plugins.stores.memory import Memory
from rdflib.store import Store

from .notation3 import RDFSink, SinkParser


def becauseSubGraph(*args, **kwargs):  # noqa: N802
    pass


class TrigSinkParser(SinkParser):
    def __init__(self, *args: Any, preserve_empty_graphs: bool = False, **kwargs: Any):
        super(TrigSinkParser, self).__init__(*args, **kwargs)
        # When True, every graph block registers its graph in the store, even
        # if the block turns out to be empty.
        self._preserve_empty_graphs = preserve_empty_graphs

    def directiveOrStatement(self, argstr: str, h: int) -> int:  # noqa: N802
        # import pdb; pdb.set_trace()

        i = self.skipSpace(argstr, h)
        if i < 0:
            return i  # EOF

        j = self.graph(argstr, i)
        if j >= 0:
            return j

        j = self.sparqlDirective(argstr, i)
        if j >= 0:
            return j

        j = self.directive(argstr, i)
        if j >= 0:
            return self.checkDot(argstr, j)

        j = self.statement(argstr, i)
        if j >= 0:
            return self.checkDot(argstr, j)

        return j

    def labelOrSubject(  # noqa: N802
        self, argstr: str, i: int, res: MutableSequence[Any]
    ) -> int:
        j = self.skipSpace(argstr, i)
        if j < 0:
            return j  # eof
        i = j

        j = self.uri_ref2(argstr, i, res)
        if j >= 0:
            return j

        if argstr[i] == "[":
            j = self.skipSpace(argstr, i + 1)
            if j < 0:
                self.BadSyntax(argstr, i, "Expected ] got EOF")
            if argstr[j] == "]":
                res.append(self.blankNode())
                return j + 1
        return -1

    def graph(self, argstr: str, i: int) -> int:
        """
        Parse trig graph, i.e.

           <urn:graphname> = { .. triples .. }

        return -1 if it doesn't look like a graph-decl
        raise Exception if it looks like a graph, but isn't.
        """

        need_graphid = False
        # import pdb; pdb.set_trace()
        j = self.sparqlTok("GRAPH", argstr, i)  # optional GRAPH keyword
        if j >= 0:
            i = j
            need_graphid = True

        r: MutableSequence[Any] = []
        j = self.labelOrSubject(argstr, i, r)
        if j >= 0:
            graph = r[0]
            i = j
        elif need_graphid:
            self.BadSyntax(argstr, i, "GRAPH keyword must be followed by graph name")
        else:
            graph = self._store.graph.identifier  # hack

        j = self.skipSpace(argstr, i)
        if j < 0:
            self.BadSyntax(argstr, i, "EOF found when expected graph")

        if argstr[j : j + 1] == "=":  # optional = for legacy support
            i = self.skipSpace(argstr, j + 1)
            if i < 0:
                self.BadSyntax(argstr, i, "EOF found when expecting '{'")
        else:
            i = j

        if argstr[i : i + 1] != "{":
            return -1  # the node wasn't part of a graph

        j = i + 1

        if self._context is not None:
            self.BadSyntax(argstr, i, "Nested graphs are not allowed")

        oldParentContext = self._parentContext  # noqa: N806
        self._parentContext = self._context
        reason2 = self._reason2
        self._reason2 = becauseSubGraph
        # type error: Incompatible types in assignment (expression has type "Graph", variable has type "Optional[Formula]")
        self._context = self._store.newGraph(graph)  # type: ignore[assignment]
        if self._preserve_empty_graphs:
            # Register the graph in the store even if the block turns out to
            # be empty, so that empty named graphs survive the round-trip.
            # Repeating the same graph name still yields the same graph and
            # never clears triples already read into it.
            # type error: Argument 1 to "add_graph" of "Store" has incompatible type "Optional[Formula]"; expected "Graph"
            self._store.graph.store.add_graph(self._context)  # type: ignore[arg-type]

        while 1:
            i = self.skipSpace(argstr, j)
            if i < 0:
                self.BadSyntax(argstr, i, "needed '}', found end.")

            if argstr[i : i + 1] == "}":
                j = i + 1
                break

            j = self.directiveOrStatement(argstr, i)
            if j < 0:
                self.BadSyntax(argstr, i, "expected statement or '}'")

        self._context = self._parentContext
        self._reason2 = reason2
        self._parentContext = oldParentContext
        # res.append(subj.close())    # No use until closed
        return j


class TrigParser(Parser):
    """
    An RDFLib parser for TriG

    """

    def __init__(self):
        #: Prefix bindings declared by the most recently parsed document.
        self.document_bindings: Dict[str, str] = {}

    def parse(
        self,
        source: InputSource,
        graph: Graph,
        encoding: str = "utf-8",
        preserve_empty_graphs: bool = False,
    ) -> None:
        if encoding not in [None, "utf-8"]:
            raise Exception(
                # type error: Unsupported left operand type for % ("Tuple[str, str]")
                ("TriG files are always utf-8 encoded, ", "I was passed: %s")  # type: ignore[operator]
                % encoding
            )

        # we're currently being handed a Graph, not a ConjunctiveGraph
        assert graph.store.context_aware, "TriG Parser needs a context-aware store!"

        conj_graph = ConjunctiveGraph(store=graph.store, identifier=graph.identifier)
        conj_graph.default_context = graph  # TODO: CG __init__ should have a
        # default_context arg
        # TODO: update N3Processor so that it can use conj_graph as the sink
        conj_graph.namespace_manager = graph.namespace_manager

        sink = RDFSink(conj_graph)

        baseURI = conj_graph.absolutize(  # noqa: N806
            source.getPublicId() or source.getSystemId() or ""
        )
        p = TrigSinkParser(
            sink,
            baseURI=baseURI,
            turtle=True,
            preserve_empty_graphs=preserve_empty_graphs,
        )

        stream = source.getCharacterStream()  # try to get str stream first
        if not stream:
            # fallback to get the bytes stream
            stream = source.getByteStream()
        p.loadStream(stream)

        self.document_bindings = p._bindings
        for prefix, namespace in p._bindings.items():
            conj_graph.bind(prefix, namespace)

        # return ???


# Name-mangled attributes of rdflib.plugins.stores.memory.Memory that hold
# the store's mutable state. ``preserve_empty_graphs`` only supports the
# Memory store, so its state can be snapshotted and restored directly.
_MEMORY_DEEP_STATE_KEYS = (
    "_Memory__spo",
    "_Memory__pos",
    "_Memory__osp",
    "_Memory__namespace",
    "_Memory__prefix",
    "_Memory__tripleContexts",
    "_Memory__contextTriples",
    "_Memory__defaultContexts",
)

# These containers only ever gain entries during an import; the Graph objects
# they hold are shared, so a shallow copy of the container is enough.
_MEMORY_SHALLOW_STATE_KEYS = (
    "_Memory__all_contexts",
    "_Memory__context_obj_map",
)


def _memory_store_snapshot(store: Store) -> Dict[str, Any]:
    """Snapshot the mutable state of a Memory store."""
    snapshot = {
        key: copy.deepcopy(getattr(store, key)) for key in _MEMORY_DEEP_STATE_KEYS
    }
    snapshot.update(
        {key: copy.copy(getattr(store, key)) for key in _MEMORY_SHALLOW_STATE_KEYS}
    )
    return snapshot


def _memory_store_restore(store: Store, snapshot: Dict[str, Any]) -> None:
    """Restore a Memory store to a state made with _memory_store_snapshot."""
    for key, value in snapshot.items():
        setattr(store, key, value)


def parse_trig_preserve_empty(
    dataset: Dataset,
    source: Any = None,
    publicID: Any = None,  # noqa: N803
    format: Any = None,
    location: Any = None,
    file: Any = None,
    data: Any = None,
    extra_args: Any = None,
) -> Graph:
    """
    Parse TriG *data* into *dataset*, preserving empty named graphs.

    The document is first parsed into a throwaway dataset and only merged
    into *dataset* once the whole document has been parsed successfully, so
    the import is atomic: if anything goes wrong, *dataset* is left
    untouched and a :class:`ValueError` is raised.

    Only the default Memory store is supported and the document must be
    given as ``data`` in the form of :class:`str` or UTF-8 encoded
    :class:`bytes`; any other usage raises :class:`ValueError`.

    Returns the default graph of *dataset*.
    """
    if format != "trig":
        raise ValueError(
            "preserve_empty_graphs=True is only supported for the 'trig' format"
        )
    if (
        source is not None
        or location is not None
        or file is not None
        or publicID is not None
    ):
        raise ValueError(
            "preserve_empty_graphs=True only supports parsing from the 'data' argument"
        )
    if extra_args:
        raise ValueError(
            "preserve_empty_graphs=True does not support additional arguments: %s"
            % ", ".join(sorted(extra_args))
        )
    if not isinstance(dataset.store, Memory):
        raise ValueError("preserve_empty_graphs=True requires the default Memory store")
    if isinstance(data, bytes):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("data is not valid UTF-8: %s" % (exc,)) from exc
    elif isinstance(data, str):
        text = data
    else:
        raise ValueError(
            "preserve_empty_graphs=True requires 'data' as str or UTF-8 encoded bytes"
        )

    # Parse the document into a throwaway dataset first. This registers the
    # empty named graphs and scopes blank node labels to this document, so
    # that re-importing the same document yields fresh blank nodes. Any
    # error raised here leaves *dataset* untouched.
    staging = Dataset(store=Memory())
    parser = TrigParser()
    try:
        parser.parse(
            StringInputSource(text),
            staging.default_context,
            preserve_empty_graphs=True,
        )
    except Exception as exc:
        raise ValueError("could not parse TriG data: %s" % (exc,)) from exc

    # The parse succeeded; merge the staging dataset into *dataset*. Guard
    # the merge with a snapshot so that even an unexpected failure here
    # cannot leave the dataset half-updated.
    store = dataset.store
    snapshot = _memory_store_snapshot(store)
    try:
        default_identifier = dataset.default_context.identifier
        for context in staging.graphs():
            if context.identifier == default_identifier:
                target = dataset.default_context
            else:
                # Dataset.graph() registers the graph even when it stays
                # empty, returns the same graph for repeated names, and
                # shares the store with Graph objects obtained earlier.
                target = dataset.graph(context.identifier)
            for triple in context:
                target.add(triple)
        for prefix, namespace in parser.document_bindings.items():
            dataset.bind(prefix, namespace)
    except Exception as exc:
        _memory_store_restore(store, snapshot)
        raise ValueError("could not import TriG data: %s" % (exc,)) from exc
    return dataset.default_context
