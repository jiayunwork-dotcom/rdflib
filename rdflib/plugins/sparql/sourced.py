"""
Source tracking for in-memory :class:`~rdflib.graph.Dataset` instances.

A dataset created with ``track_sources=True`` keeps every quad together with
the name of the source (for example the name of an institution's TriG file)
that asserted it.  Several sources may assert the same quad: retracting one
source never removes quads that other sources still assert.

Source tracking is enabled through :class:`~rdflib.graph.Dataset` and the two
write entry points :meth:`~rdflib.graph.Dataset.replace_source` and
:meth:`~rdflib.graph.Dataset.update_source`; this module is not meant to be
used directly.  Only datasets backed by the in-memory
:class:`~rdflib.plugins.stores.memory.Memory` store and created with
``default_union=False`` support source tracking.

All other mutation interfaces of the dataset and of its constituent graphs
raise :class:`PermissionError` while source tracking is enabled, because such
writes cannot be attributed to a source.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Generator,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
)

from rdflib.graph import DATASET_DEFAULT_GRAPH_ID
from rdflib.plugins.sparql.algebra import translateQuery, translateUpdate
from rdflib.plugins.sparql.evaluate import evalBGP, evalPart, evalQuery
from rdflib.plugins.sparql.evalutils import _fillTemplate, _join
from rdflib.plugins.sparql.parser import parseQuery, parseUpdate
from rdflib.plugins.sparql.parserutils import CompValue
from rdflib.plugins.sparql.processor import SPARQLResult
from rdflib.plugins.sparql.sparql import QueryContext
from rdflib.store import Store
from rdflib.term import BNode, Identifier, URIRef, Variable

if TYPE_CHECKING:
    from rdflib.graph import Dataset, Graph
    from rdflib.plugins.stores.memory import Memory
    from rdflib.query import Result as ResultType

__all__ = ["SourceTracker", "GuardedMemory"]

#: Algebra node names that are never legal inside a sourced request.  These
#: correspond to the SPARQL ``SERVICE``, ``FROM`` / ``FROM NAMED`` and
#: ``USING`` / ``USING NAMED`` constructs.  ``WITH`` is handled separately
#: because it appears as an attribute on a ``Modify`` node rather than as a
#: node of its own.
_FORBIDDEN_NODE_NAMES = frozenset(
    {
        "ServiceGraphPattern",
        "DatasetClause",
        "UsingClause",
    }
)

#: A quad as exposed by :meth:`rdflib.graph.Dataset.quads`: the fourth element
#: is ``None`` for the default graph and otherwise the graph identifier.
_IdentifiedQuad = Tuple[Identifier, Identifier, Identifier, Optional[Identifier]]


def _iter_algebra_nodes(value: Any) -> Iterator[Any]:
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
            "source-tracked datasets only support SELECT and ASK queries, "
            f"not {algebra.name}"
        )
    for node in _iter_algebra_nodes(algebra):
        if node.name in _FORBIDDEN_NODE_NAMES:
            raise ValueError(
                f"{node.name} is not allowed in queries on a source-tracked dataset"
            )


def _validate_update_operation(operation: CompValue) -> None:
    if operation.name not in ("Modify", "DeleteWhere"):
        raise ValueError(
            "update_source only supports a single DELETE/INSERT update with a "
            f"WHERE clause, not {operation.name}"
        )
    if operation.name == "Modify":
        if getattr(operation, "withClause", None) is not None:
            raise ValueError("the WITH clause is not allowed in update_source")
        if getattr(operation, "using", None):
            raise ValueError(
                "the USING / USING NAMED clauses are not allowed in update_source"
            )
    for node in _iter_algebra_nodes(operation):
        if node.name in _FORBIDDEN_NODE_NAMES:
            raise ValueError(f"{node.name} is not allowed in update_source")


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
    operations = parsed.algebra
    if len(operations) != 1:
        raise ValueError(
            "update_source accepts exactly one DELETE/INSERT statement, "
            f"got {len(operations)}"
        )
    _validate_update_operation(operations[0])
    return parsed


class GuardedMemory(Store):
    """A write-guarding wrapper around the in-memory ``Memory`` store.

    Reads and store-internal graph bookkeeping are delegated to the wrapped
    :class:`~rdflib.plugins.stores.memory.Memory` store.  Triple-level
    mutations and graph removal are refused with :class:`PermissionError`
    unless the owning :class:`SourceTracker` is currently applying an
    attributed change through a bulk commit.

    The wrapper deliberately mirrors the public surface of ``Store`` so that
    :class:`~rdflib.graph.Graph` and :class:`~rdflib.graph.Dataset` instances
    cannot tell it apart from an ordinary store.
    """

    context_aware = True
    formula_aware = True
    graph_aware = True
    transaction_aware = False

    def __init__(self, store: Memory, tracker: SourceTracker):
        super().__init__()
        # Name-mangled attributes, kept off the delegated attribute surface.
        self.__dict__["_GuardedMemory__store"] = store
        self.__dict__["_GuardedMemory__tracker"] = tracker

    @property
    def wrapped_store(self) -> Memory:
        """The unwrapped in-memory store backing this guard."""
        return self.__store

    @property
    def tracker(self) -> SourceTracker:
        """The source tracker that owns this guarded store."""
        return self.__tracker

    # ------------------------------------------------------------------
    # Pickling support: persist the underlying Memory store directly.  The
    # dataset restores tracking state itself in Dataset.__setstate__.
    # ------------------------------------------------------------------
    def __getstate__(self) -> Any:
        return self.__store

    def __setstate__(self, state: Any) -> None:
        self.__dict__["_GuardedMemory__store"] = state
        self.__dict__["_GuardedMemory__tracker"] = None

    # ------------------------------------------------------------------
    # Attribute delegation for everything not overridden below.
    # ------------------------------------------------------------------
    def __getattr__(self, name: str) -> Any:
        return getattr(self.__store, name)

    @property
    def identifier(self) -> Any:
        return self.__store.identifier

    @identifier.setter
    def identifier(self, value: Any) -> None:
        self.__store.identifier = value

    # ------------------------------------------------------------------
    # Refused mutations
    # ------------------------------------------------------------------
    def _guard(self) -> None:
        if not self.__tracker.bulk_active:
            raise PermissionError(
                "direct triple and graph modifications are not allowed on a "
                "source-tracked Dataset; use Dataset.replace_source() or "
                "Dataset.update_source()"
            )

    def add(self, triple: Any, context: Any, quoted: bool = False) -> None:
        self._guard()
        self.__store.add(triple, context, quoted=quoted)

    def addN(self, quads: Iterable[Any]) -> None:
        self._guard()
        self.__store.addN(quads)

    def remove(self, triple_pattern: Any, context: Any = None) -> None:
        self._guard()
        self.__store.remove(triple_pattern, context)

    def remove_graph(self, graph: Any) -> None:
        self._guard()
        self.__store.remove_graph(graph)

    # ------------------------------------------------------------------
    # Delegated read / bookkeeping surface
    # ------------------------------------------------------------------
    def triples(self, triple_pattern: Any, context: Any = None) -> Any:
        return self.__store.triples(triple_pattern, context)

    def triples_choices(self, triple: Any, context: Any = None) -> Any:
        return self.__store.triples_choices(triple, context)

    def __len__(self, context: Any = None) -> int:
        return self.__store.__len__(context)

    def contexts(self, triple: Any = None) -> Any:
        return self.__store.contexts(triple)

    def add_graph(self, graph: Any) -> None:
        # Graph bookkeeping only; it adds no triples.  The dataset needs
        # this while building views of newly imported named graphs.
        self.__store.add_graph(graph)

    def bind(self, prefix: str, namespace: URIRef, override: bool = True) -> None:
        self.__store.bind(prefix, namespace, override)

    def namespace(self, prefix: str) -> Any:
        return self.__store.namespace(prefix)

    def prefix(self, namespace: URIRef) -> Any:
        return self.__store.prefix(namespace)

    def namespaces(self) -> Any:
        return self.__store.namespaces()

    def query(self, *args: Any, **kwargs: Any) -> Any:
        return self.__store.query(*args, **kwargs)

    def update(self, *args: Any, **kwargs: Any) -> None:
        # Memory.update raises NotImplementedError anyway; refuse directly
        # so callers cannot bypass the write guard through a store update.
        self._guard()

    def open(self, *args: Any, **kwargs: Any) -> Any:
        return self.__store.open(*args, **kwargs)

    def close(self, *args: Any, **kwargs: Any) -> None:
        self.__store.close(*args, **kwargs)

    def destroy(self, configuration: str) -> None:
        self._guard()
        self.__store.destroy(configuration)

    def commit(self) -> None:
        self.__store.commit()

    def rollback(self) -> None:
        self.__store.rollback()

    def gc(self) -> None:
        self.__store.gc()


class SourceTracker:
    """Holds the source provenance of a source-tracked dataset.

    The tracker is the only component allowed to mutate the guarded store.
    Every public operation takes the dataset lock so that concurrent reads
    and writes are equivalent to some serial ordering.
    """

    def __init__(self, dataset: Dataset, store: Memory):
        self._dataset = dataset
        self._lock = threading.RLock()
        self.bulk_active = False
        #: source name -> set of quads asserted by that source, where the
        #: fourth element is ``None`` for the default graph.
        self._source_quads: Dict[str, Set[_IdentifiedQuad]] = {}
        #: quad -> set of source names asserting it.
        self._quad_sources: Dict[_IdentifiedQuad, Set[str]] = {}
        self._guarded_store = GuardedMemory(store, self)

    # ------------------------------------------------------------------
    # Properties and helpers
    # ------------------------------------------------------------------
    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @property
    def guarded_store(self) -> GuardedMemory:
        return self._guarded_store

    @contextmanager
    def bulk(self) -> Generator[None, None, None]:
        """Allow attributed writes to reach the underlying store.

        The guard is only ever opened while the dataset lock is held, so
        other threads cannot observe partially applied changes.
        """
        with self._lock:
            previous = self.bulk_active
            self.bulk_active = True
            try:
                yield
            finally:
                self.bulk_active = previous

    def _normalise_quad(self, quad: Any) -> _IdentifiedQuad:
        if len(quad) == 3:
            s, p, o = quad
            g: Optional[Identifier] = None
        elif len(quad) == 4:
            s, p, o, g = quad
            # Older Dataset.quads implementations hand back Graph objects
            # instead of their identifiers; unwrap them defensively.
            if hasattr(g, "identifier"):
                g = g.identifier
            # Note: BNode (and URIRef) inherit from str, so the BNode and
            # URIRef checks must come before the plain str check.
            if isinstance(g, BNode):
                raise ValueError(
                    f"named graph identifiers must be URIRef, got BNode: {g.n3()}"
                )
            elif isinstance(g, URIRef):
                g = g
            elif isinstance(g, str):
                g = URIRef(g)
            elif g is None:
                g = None
            else:
                raise ValueError(
                    "named graph identifiers must be URIRef, got "
                    f"{g!r} of type {type(g).__name__}"
                )
        else:
            raise ValueError(
                f"a quad must have three or four elements, got {len(quad)} elements"
            )
        if g == DATASET_DEFAULT_GRAPH_ID:
            g = None
        return s, p, o, g

    def _graph_for(self, graph_id: Optional[Identifier]) -> Graph:
        if graph_id is None:
            return self._dataset.default_context
        return self._dataset.graph(graph_id)

    def _commit_quads(
        self,
        removed: Iterable[_IdentifiedQuad],
        added: Iterable[_IdentifiedQuad],
    ) -> None:
        """Apply a prepared set of quad removals and additions to the store.

        Must be called inside :meth:`bulk`, with provenance indices already
        updated by the caller.
        """
        removed = list(removed)
        added = list(added)
        store = self._guarded_store
        for s, p, o, g in removed:
            graph = self._graph_for(g)
            store.remove((s, p, o), context=graph)
        for s, p, o, g in added:
            graph = self._graph_for(g)
            store.add((s, p, o), context=graph, quoted=False)

    def _replace_provenance(
        self,
        name: str,
        new_quads: Set[_IdentifiedQuad],
    ) -> Tuple[Set[_IdentifiedQuad], Set[_IdentifiedQuad]]:
        """Update the provenance indices and return store-level changes.

        Returns ``(removed, added)``: quads that no source asserts anymore
        and quads that are newly asserted by at least one source.
        """
        old_quads = self._source_quads.get(name, set())
        removed_from_source = old_quads - new_quads
        added_to_source = new_quads - old_quads

        store_removed: Set[_IdentifiedQuad] = set()
        for quad in removed_from_source:
            sources = self._quad_sources[quad]
            sources.discard(name)
            if not sources:
                del self._quad_sources[quad]
                store_removed.add(quad)

        store_added: Set[_IdentifiedQuad] = set()
        for quad in added_to_source:
            existing = self._quad_sources.get(quad)
            if existing is None:
                self._quad_sources[quad] = {name}
                store_added.add(quad)
            else:
                existing.add(name)

        if new_quads:
            self._source_quads[name] = set(new_quads)
        else:
            self._source_quads.pop(name, None)
        return store_removed, store_added

    # ------------------------------------------------------------------
    # Read entry points
    # ------------------------------------------------------------------
    def sources_for(self, quad: Any) -> Set[str]:
        normalised = self._normalise_quad(quad)
        with self._lock:
            return set(self._quad_sources.get(normalised, set()))

    def quads(self, quad_pattern: Any = None) -> List[_IdentifiedQuad]:
        with self._lock:
            # Materialise while holding the lock so the result never
            # observes a concurrent write that started after this call.
            return [
                self._normalise_quad(quad)
                for quad in self._dataset.quads_untracked(quad_pattern)
            ]

    def triples(self, triple_or_quad: Any, context: Any = None) -> List[Any]:
        with self._lock:
            return list(self._dataset.triples_untracked(triple_or_quad, context))

    def contexts(self, triple: Any = None) -> List[Graph]:
        with self._lock:
            return list(self._dataset.contexts_untracked(triple))

    def query(self, text_or_query: Any) -> ResultType:
        from rdflib.plugins.sparql.sparql import Query

        if isinstance(text_or_query, Query):
            parsed = text_or_query
            _validate_query_algebra(parsed.algebra)
        else:
            parsed = _parse_query(text_or_query)
        with self._lock:
            snapshot = self._new_snapshot()
            result_map = evalQuery(snapshot, parsed)
            if result_map["type_"] == "SELECT":
                # Materialise the bindings now, while the snapshot is still
                # available, so later iteration cannot touch the live store.
                result_map = dict(result_map)
                result_map["bindings"] = list(result_map["bindings"])
        return SPARQLResult(result_map)

    def _new_snapshot(self) -> Dataset:
        """Build a private, untracked dataset with the current union quads."""
        from rdflib.graph import Dataset

        snapshot = Dataset()
        for quad in self._dataset.quads_untracked((None, None, None, None)):
            s, p, o, g = self._normalise_quad(quad)
            if g is None:
                snapshot.default_context.add((s, p, o))
            else:
                snapshot.graph(g).add((s, p, o))
        return snapshot

    # ------------------------------------------------------------------
    # Write entry points
    # ------------------------------------------------------------------
    def replace_source(self, name: str, data: Union[str, bytes]) -> None:
        self._check_name(name)
        if not isinstance(data, (str, bytes)):
            raise ValueError(
                "data must be a TriG document as str or bytes, got "
                f"{type(data).__name__}"
            )
        # Parse into a private dataset first: a parse failure must leave
        # every existing source untouched.  A fresh parser/dataset per call
        # also guarantees that blank nodes from different imports never
        # share identity.
        from rdflib.graph import Dataset

        parsed = Dataset()
        try:
            parsed.parse(data=data, format="trig")
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(f"invalid TriG document: {error}") from error

        new_quads: Set[_IdentifiedQuad] = set()
        for s, p, o, g in parsed.quads((None, None, None, None)):
            new_quads.add(self._normalise_quad((s, p, o, g)))

        with self._lock:
            store_removed, store_added = self._replace_provenance(name, new_quads)
            with self.bulk():
                self._commit_quads(store_removed, store_added)
        return None

    def update_source(self, name: str, text: str) -> None:
        self._check_name(name)
        if not isinstance(text, str):
            raise ValueError(f"update text must be a string, got {type(text).__name__}")
        parsed_update = _parse_update(text)
        operation = parsed_update.algebra[0]

        with self._lock:
            snapshot = self._new_snapshot()
            deleted: Set[_IdentifiedQuad] = set()
            inserted: Set[_IdentifiedQuad] = set()
            if operation.name == "DeleteWhere":
                self._collect_delete_where(snapshot, operation, deleted)
            else:
                self._collect_modify(snapshot, operation, deleted, inserted)

            # An insert wins when the same quad is both deleted and
            # inserted within this update.
            deleted -= inserted

            current = set(self._source_quads.get(name, set()))
            new_quads = (current - deleted) | inserted
            store_removed, store_added = self._replace_provenance(name, new_quads)
            with self.bulk():
                self._commit_quads(store_removed, store_added)
        return None

    # ------------------------------------------------------------------
    # Update execution
    # ------------------------------------------------------------------
    @staticmethod
    def _check_name(name: Any) -> None:
        if not isinstance(name, str) or name == "":
            raise ValueError(
                "source name must be a non-empty string, got "
                f"{name!r} of type {type(name).__name__}"
            )

    def _resolve_graph_term(
        self, graph_term: Any, solution: Any
    ) -> Optional[Identifier]:
        """Resolve a template graph key against a solution mapping.

        ``None`` means the template targets the default graph.  A variable
        resolves through the solution; an unbound variable means the
        surrounding template quad must be skipped.  Named graph identifiers
        must be :class:`~rdflib.term.URIRef`.
        """
        if graph_term is None:
            return None
        if isinstance(graph_term, Variable):
            graph_id = solution.get(graph_term)
            if graph_id is None:
                return None
        else:
            graph_id = graph_term
        if graph_id == DATASET_DEFAULT_GRAPH_ID:
            return None
        if isinstance(graph_id, BNode) or not isinstance(graph_id, URIRef):
            raise ValueError(
                "named graph identifiers must be URIRef, got "
                f"{graph_id!r} of type {type(graph_id).__name__}"
            )
        return graph_id

    def _check_static_graph_keys(self, quads: Mapping[Any, Any]) -> None:
        """Validate graph keys that are known without evaluating WHERE."""
        for graph_term in quads:
            if isinstance(graph_term, Variable) or graph_term is None:
                continue
            if graph_term == DATASET_DEFAULT_GRAPH_ID:
                continue
            if not isinstance(graph_term, URIRef):
                raise ValueError(
                    "named graph identifiers must be URIRef, got "
                    f"{graph_term!r} of type {type(graph_term).__name__}"
                )

    def _collect_delete_where(
        self,
        snapshot: Dataset,
        operation: CompValue,
        deleted: Set[_IdentifiedQuad],
    ) -> None:
        self._check_static_graph_keys(operation.quads)
        ctx = QueryContext(snapshot, initBindings={})
        res = evalBGP(ctx, operation.triples)
        for graph_term, template in operation.quads.items():
            graph = snapshot.get_context(graph_term)
            pushed = ctx.pushGraph(graph)
            res = _join(res, list(evalBGP(pushed, template)))

        for solution in res:
            # Template triples outside a GRAPH block target the default
            # graph (represented by None).
            for triple in _fillTemplate(operation.triples, solution):
                deleted.add(self._normalise_quad((*triple, None)))
            for graph_term, template in operation.quads.items():
                graph_id = self._resolve_graph_term(graph_term, solution)
                if graph_id is None and isinstance(graph_term, Variable):
                    # Unbound graph variable: skip this template.
                    continue
                for triple in _fillTemplate(template, solution):
                    deleted.add(self._normalise_quad((*triple, graph_id)))

    def _collect_modify(
        self,
        snapshot: Dataset,
        operation: CompValue,
        deleted: Set[_IdentifiedQuad],
        inserted: Set[_IdentifiedQuad],
    ) -> None:
        for clause_name in ("delete", "insert"):
            clause = getattr(operation, clause_name, None)
            if clause is not None:
                self._check_static_graph_keys(clause.quads)

        ctx = QueryContext(snapshot, initBindings={})
        # The WHERE clause matches the pre-update union of every source.
        results = evalPart(ctx, operation.where)

        for solution in results:
            if operation.delete is not None:
                self._collect_template(operation.delete, solution, deleted)
            if operation.insert is not None:
                self._collect_template(operation.insert, solution, inserted)

    def _collect_template(
        self,
        clause: CompValue,
        solution: Any,
        target: Set[_IdentifiedQuad],
    ) -> None:
        # Template triples outside of a GRAPH block target the default
        # graph, represented by None.
        for triple in _fillTemplate(clause.triples, solution):
            target.add(self._normalise_quad((*triple, None)))
        for graph_term, template in clause.quads.items():
            graph_id = self._resolve_graph_term(graph_term, solution)
            if graph_id is None and isinstance(graph_term, Variable):
                # Unbound graph variable: skip these template quads.
                continue
            # _fillTemplate itself drops triples whose s/p/o are not all
            # bound in the solution.
            for triple in _fillTemplate(template, solution):
                target.add(self._normalise_quad((*triple, graph_id)))
