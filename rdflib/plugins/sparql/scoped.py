"""
Scoped views over an in-memory :class:`~rdflib.graph.Dataset`.

A scoped dataset view restricts both querying and updating to a fixed set of
named graphs.  The view always presents an empty default graph, even when the
underlying :class:`~rdflib.graph.Dataset` was created with
``default_union=True``.

The view is created through :meth:`rdflib.graph.Dataset.scoped`::

    view = dataset.scoped([URIRef("http://example.org/g2")])
    result = view.query("SELECT ?s WHERE { GRAPH ?g { ?s ?p ?o } }")
    view.update("INSERT DATA { GRAPH ?g { ... } }")

Only datasets backed by the in-memory ``Memory`` store are supported; any
other store, or a list of graph identifiers that is not a list or tuple of
distinct :class:`~rdflib.term.URIRef` objects (or that contains the default
graph identifier), results in a :class:`ValueError`.
"""

from __future__ import annotations

import contextlib
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from rdflib.graph import DATASET_DEFAULT_GRAPH_ID, Dataset
from rdflib.plugins.sparql.algebra import translateQuery, translateUpdate
from rdflib.plugins.sparql.evaluate import evalBGP, evalPart
from rdflib.plugins.sparql.evalutils import _fillTemplate, _join
from rdflib.plugins.sparql.parser import parseQuery, parseUpdate
from rdflib.plugins.sparql.parserutils import CompValue
from rdflib.plugins.sparql.processor import SPARQLResult
from rdflib.plugins.sparql.sparql import FrozenBindings, QueryContext
from rdflib.query import Result
from rdflib.term import Identifier, URIRef, Variable

__all__ = ["ScopedDatasetView"]

#: Algebra node names that are never legal inside a scoped request.  These
#: correspond to the SPARQL ``SERVICE``, ``FROM`` / ``FROM NAMED``,
#: ``WITH`` and ``USING`` / ``USING NAMED`` constructs.
_FORBIDDEN_NODE_NAMES = frozenset(
    {
        "ServiceGraphPattern",
        "DatasetClause",
        "UsingClause",
    }
)

#: Update operations accepted by :meth:`ScopedDatasetView.update`.
_ALLOWED_UPDATE_NAMES = frozenset({"InsertData", "DeleteData", "DeleteWhere", "Modify"})


def _iter_algebra_nodes(value: Any):
    """Yield every :class:`CompValue` inside an algebra value.

    Traversal is recursive, so constructs hidden inside nested sub-queries
    (for example a ``SERVICE`` inside a ``SELECT`` sub-query) are found as
    well.  Algebra nodes are ordered mappings which may contain other nodes,
    lists or tuples of nodes, or plain terms.
    """
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, CompValue):
            yield current
            pending.extend(current.values())
        elif isinstance(current, (list, tuple)):
            pending.extend(current)


def _validate_query_algebra(algebra: CompValue) -> None:
    if algebra.name not in ("SelectQuery", "AskQuery"):
        raise ValueError(
            f"scoped views only support SELECT and ASK queries, not {algebra.name}"
        )
    for node in _iter_algebra_nodes(algebra):
        if node.name in _FORBIDDEN_NODE_NAMES:
            raise ValueError(
                f"{node.name} is not allowed in queries through a scoped view"
            )


def _validate_update_algebra(update: Any) -> None:
    for operation in update.algebra:
        if operation.name not in _ALLOWED_UPDATE_NAMES:
            raise ValueError(
                "scoped views only support INSERT DATA, DELETE DATA and "
                f"INSERT/DELETE updates with a WHERE clause, "
                f"not {operation.name}"
            )
        if operation.name == "Modify":
            if getattr(operation, "withClause", None) is not None:
                raise ValueError(
                    "the WITH clause is not allowed in updates through a scoped view"
                )
            if getattr(operation, "using", None):
                raise ValueError(
                    "the USING / USING NAMED clauses are not allowed in "
                    "updates through a scoped view"
                )
        for node in _iter_algebra_nodes(operation):
            if node.name in _FORBIDDEN_NODE_NAMES:
                raise ValueError(
                    f"{node.name} is not allowed in updates through a scoped view"
                )


def _parse_query(text: str) -> Any:
    try:
        parsed = translateQuery(parseQuery(text))
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(f"invalid SPARQL query: {error}") from error
    _validate_query_algebra(parsed.algebra)
    return parsed


def _parse_update(text: str) -> Any:
    try:
        parsed = translateUpdate(parseUpdate(text))
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(f"invalid SPARQL update: {error}") from error
    _validate_update_algebra(parsed)
    return parsed


#: A recorded change: (action, graph identifier, triple), where action is
#: either ``"add"`` or ``"remove"``.
_ReplayEntry = Tuple[str, Identifier, Tuple[Identifier, Identifier, Identifier]]


class ScopedDatasetView:
    """A restricted, read/write view over a subset of a dataset's graphs.

    Instances are created through :meth:`rdflib.graph.Dataset.scoped` and are
    not meant to be instantiated directly.

    The set of visible graph identifiers is fixed at creation time: later
    mutation of the sequence passed to :meth:`~rdflib.graph.Dataset.scoped`
    does not affect the view.
    """

    def __init__(self, dataset: Dataset, graph_ids: Sequence[URIRef]):
        self._dataset = dataset
        # Copy the identifiers so later mutation of the caller's sequence
        # cannot change the scope of this view.
        self._graph_ids: Tuple[URIRef, ...] = tuple(graph_ids)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @property
    def graph_ids(self) -> Tuple[URIRef, ...]:
        """The named graphs visible through this view."""
        return self._graph_ids

    def _new_snapshot(self) -> Dataset:
        """Build a private dataset containing only the scoped named graphs.

        The snapshot's default graph is always empty.  Named graphs that are
        part of the scope but do not currently exist in the dataset are
        simply absent from the snapshot; inserting into them later creates
        them in the underlying dataset.
        """
        snapshot = Dataset()
        source = self._dataset
        existing = {context.identifier: context for context in source.contexts()}
        for graph_id in self._graph_ids:
            context = existing.get(graph_id)
            if context is not None and len(context) > 0:
                target = snapshot.graph(graph_id)
                target.addN((s, p, o, target) for s, p, o in context)
        return snapshot

    def _check_graph_ref(self, graph_id: Optional[Identifier]) -> None:
        """Raise :class:`PermissionError` for an out-of-scope graph.

        ``None`` means an unbound graph variable: the corresponding triple is
        skipped rather than rejected.
        """
        if graph_id is None:
            return
        if not isinstance(graph_id, URIRef):
            raise PermissionError(
                "only named graphs identified by a URIRef may be written "
                f"through a scoped view, got {graph_id!r}"
            )
        if graph_id == DATASET_DEFAULT_GRAPH_ID:
            raise PermissionError(
                "writing to the default graph is not allowed through a scoped view"
            )
        if graph_id not in self._graph_ids:
            raise PermissionError(f"graph {graph_id} is not part of this scoped view")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def query(self, text: str) -> Result:
        """Run a SELECT or ASK query against the scoped named graphs.

        The query is evaluated against a consistent copy of the visible
        named graphs taken during the call, so iterating over a SELECT
        result after the call returns never observes data that changed
        afterwards.  The default graph of the view is always empty.
        """
        parsed = _parse_query(text)
        lock = self._dataset._scoped_view_lock
        with lock:
            snapshot = self._new_snapshot()
            result_map = self._evaluate(snapshot, parsed)
        if result_map["type_"] == "SELECT":
            # Materialise the bindings now, while the snapshot is still
            # available, so later iteration cannot touch the live dataset.
            result_map = dict(result_map)
            result_map["bindings"] = list(result_map["bindings"])
        return SPARQLResult(result_map)

    @staticmethod
    def _evaluate(snapshot: Dataset, parsed: Any) -> Mapping[str, Any]:
        from rdflib.plugins.sparql.evaluate import evalQuery

        return evalQuery(snapshot, parsed)

    def update(self, text: str) -> None:
        """Apply an INSERT/DELETE update to the scoped named graphs.

        Only ``INSERT DATA``, ``DELETE DATA`` and INSERT/DELETE operations
        with a WHERE clause (including ``DELETE WHERE`` and updates sharing a
        single WHERE between INSERT and DELETE templates) are accepted.

        Every write must target one of the view's named graphs; writes to
        the default graph, to graphs outside the scope or to graphs not
        identified by a :class:`~rdflib.term.URIRef` raise
        :class:`PermissionError`.  If any statement of the batch fails, no
        change from the batch remains in the underlying dataset.
        """
        parsed = _parse_update(text)
        lock = self._dataset._scoped_view_lock
        with lock:
            snapshot = self._new_snapshot()
            replay: List[_ReplayEntry] = []
            for operation in parsed.algebra:
                self._execute_operation(snapshot, operation, replay)
            # Every statement succeeded: commit the recorded changes to the
            # underlying dataset, still holding the lock so concurrent view
            # calls are serialised.  A source-tracked dataset refuses
            # unattributed writes through its store guard, so the replay
            # runs inside the tracker's bulk commit context.
            dataset = self._dataset
            if getattr(dataset, "_track_sources", False):
                # A source-tracked dataset refuses unattributed writes
                # through its store guard, so the replay runs inside the
                # tracker's bulk commit context.
                commit_context: contextlib.AbstractContextManager[None] = (
                    dataset._tracker.bulk()
                )
            else:
                commit_context = contextlib.nullcontext()
            with commit_context:
                for action, graph_id, triple in replay:
                    graph = dataset.graph(graph_id)
                    if action == "add":
                        graph.add(triple)
                    else:
                        graph.remove(triple)
        return None

    # ------------------------------------------------------------------
    # Update execution
    # ------------------------------------------------------------------
    def _execute_operation(
        self,
        snapshot: Dataset,
        operation: CompValue,
        replay: List[_ReplayEntry],
    ) -> None:
        if operation.name == "InsertData":
            self._execute_data(snapshot, operation, replay, deleting=False)
        elif operation.name == "DeleteData":
            self._execute_data(snapshot, operation, replay, deleting=True)
        elif operation.name == "DeleteWhere":
            self._execute_delete_where(snapshot, operation, replay)
        else:  # Modify
            self._execute_modify(snapshot, operation, replay)

    def _check_static_quads(self, quads: Mapping[Identifier, Any]) -> None:
        """Check graph identifiers known without evaluating a WHERE clause."""
        for graph_id in quads:
            if isinstance(graph_id, Variable):
                continue
            self._check_graph_ref(graph_id)

    def _record_triples(
        self,
        snapshot: Dataset,
        replay: List[_ReplayEntry],
        action: str,
        graph_id: Identifier,
        triples: Sequence[Tuple[Identifier, Identifier, Identifier]],
    ) -> None:
        graph = snapshot.graph(graph_id)
        for triple in triples:
            if action == "add":
                graph.add(triple)
            else:
                # Permission on the target graph is checked even when the
                # triple does not exist: the graph itself must be in scope.
                graph.remove(triple)
            replay.append((action, graph_id, triple))

    def _execute_data(
        self,
        snapshot: Dataset,
        operation: CompValue,
        replay: List[_ReplayEntry],
        deleting: bool,
    ) -> None:
        if operation.triples:
            # Template triples without a GRAPH block target the default
            # graph, which a scoped view never exposes for writing.
            raise PermissionError(
                "writing triples without a GRAPH block targets the default "
                "graph, which is not writable through a scoped view"
            )
        self._check_static_quads(operation.quads)
        action = "remove" if deleting else "add"
        for graph_id, triples in operation.quads.items():
            # Data statements cannot contain variables, but check anyway to
            # give a consistent error if the parser ever produces something
            # unexpected.
            self._check_graph_ref(graph_id)
            self._record_triples(snapshot, replay, action, graph_id, triples)

    def _execute_delete_where(
        self,
        snapshot: Dataset,
        operation: CompValue,
        replay: List[_ReplayEntry],
    ) -> None:
        if operation.triples:
            raise PermissionError(
                "deleting triples without a GRAPH block targets the default "
                "graph, which is not writable through a scoped view"
            )
        self._check_static_quads(operation.quads)

        # QueryContext needs an (even empty) initBindings mapping, otherwise
        # FrozenBindings lookups of unbound variables fail.
        ctx = QueryContext(snapshot, initBindings={})
        res = evalBGP(ctx, operation.triples)
        for graph_term, template in operation.quads.items():
            graph = snapshot.get_context(graph_term)
            pushed = ctx.pushGraph(graph)
            res = _join(res, list(evalBGP(pushed, template)))

        for solution in res:
            for graph_term, template in operation.quads.items():
                graph_id = solution.get(graph_term)
                if graph_id is None:
                    # Unbound graph variable: skip the triples for this
                    # solution.
                    continue
                self._check_graph_ref(graph_id)
                triples = list(_fillTemplate(template, solution))
                self._record_triples(snapshot, replay, "remove", graph_id, triples)

    def _execute_modify(
        self,
        snapshot: Dataset,
        operation: CompValue,
        replay: List[_ReplayEntry],
    ) -> None:
        for clause_name in ("delete", "insert"):
            clause = getattr(operation, clause_name, None)
            if clause is not None:
                if clause.triples:
                    raise PermissionError(
                        "templates without a GRAPH block target the default "
                        "graph, which is not writable through a scoped view"
                    )
                self._check_static_quads(clause.quads)

        ctx = QueryContext(snapshot, initBindings={})
        results = evalPart(ctx, operation.where)

        for solution in results:
            if operation.delete is not None:
                self._apply_template_clause(
                    snapshot,
                    operation.delete.quads,
                    solution,
                    replay,
                    deleting=True,
                )
            if operation.insert is not None:
                self._apply_template_clause(
                    snapshot,
                    operation.insert.quads,
                    solution,
                    replay,
                    deleting=False,
                )

    def _apply_template_clause(
        self,
        snapshot: Dataset,
        quads: Mapping[Identifier, Any],
        solution: FrozenBindings,
        replay: List[_ReplayEntry],
        deleting: bool,
    ) -> None:
        action = "remove" if deleting else "add"
        for graph_term, template in quads.items():
            graph_id = solution.get(graph_term)
            if graph_id is None:
                # Unbound graph variable: skip these triples.
                continue
            self._check_graph_ref(graph_id)
            # _fillTemplate itself drops triples whose s/p/o are not all
            # bound in the solution.
            triples = list(_fillTemplate(template, solution))
            self._record_triples(snapshot, replay, action, graph_id, triples)
