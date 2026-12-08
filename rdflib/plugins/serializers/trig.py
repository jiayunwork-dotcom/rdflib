"""
Trig RDF graph serializer for RDFLib.
See <http://www.w3.org/TR/trig/> for syntax specification.
"""

from __future__ import annotations

from typing import IO, TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Union

from rdflib.graph import ConjunctiveGraph, Graph
from rdflib.plugins.serializers.turtle import TurtleSerializer
from rdflib.term import BNode, Node

if TYPE_CHECKING:
    from rdflib.graph import _ContextType, _SubjectType

__all__ = ["TrigSerializer"]


class TrigSerializer(TurtleSerializer):
    short_name = "trig"
    indentString = 4 * " "

    def __init__(self, store: Union[Graph, ConjunctiveGraph]):
        self.default_context: Optional[Node]
        # Whether empty named graphs are written out as explicit empty
        # graph blocks. Set via the ``preserve_empty_graphs`` keyword
        # argument of :meth:`serialize`.
        self._preserve_empty_graphs = False
        if store.context_aware:
            if TYPE_CHECKING:
                assert isinstance(store, ConjunctiveGraph)
            self.contexts = list(store.contexts())
            self.default_context = store.default_context.identifier
            if store.default_context:
                self.contexts.append(store.default_context)
        else:
            self.contexts = [store]
            self.default_context = None

        super(TrigSerializer, self).__init__(store)

    def preprocess(self) -> None:
        for context in self.contexts:
            # do not write unnecessary prefix (ex: for an empty default graph)
            if len(context) == 0 and not self._preserve_empty_graphs:
                continue
            self.store = context
            # Don't generate a new prefix for a graph URI if one already exists
            self.getQName(context.identifier, False)
            self._subjects = {}

            for triple in context:
                self.preprocessTriple(triple)

            for subject in self._subjects.keys():
                self._references[subject] += 1

            self._contexts[context] = (self.orderSubjects(), self._subjects)

    def reset(self) -> None:
        super(TrigSerializer, self).reset()
        self._contexts: Dict[
            _ContextType,
            Tuple[List[_SubjectType], Dict[_SubjectType, bool]],
        ] = {}

    def _graph_label(self, context: _ContextType) -> str:
        """Return the label used for a named graph block."""
        identifier = context.identifier
        if isinstance(identifier, BNode):
            return identifier.n3()
        # Show the full graph URI if a prefix for it doesn't already exist
        iri = self.getQName(identifier, False)
        if iri is None:
            iri = identifier.n3()
        return iri

    def serialize(
        self,
        stream: IO[bytes],
        base: Optional[str] = None,
        encoding: Optional[str] = None,
        spacious: Optional[bool] = None,
        preserve_empty_graphs: bool = False,
        **kwargs: Any,
    ) -> None:
        self.reset()
        self._preserve_empty_graphs = preserve_empty_graphs
        self.stream = stream
        # if base is given here, use that, if not and a base is set for the graph use that
        if base is not None:
            self.base = base
        elif self.store.base is not None:
            self.base = self.store.base

        if spacious is not None:
            self._spacious = spacious

        self.preprocess()

        self.startDocument()

        firstTime = True
        for store, (ordered_subjects, subjects) in self._contexts.items():
            self._serialized = {}
            self.store = store
            self._subjects = subjects

            if not ordered_subjects:
                if (
                    self._preserve_empty_graphs
                    and self.default_context
                    and store.identifier != self.default_context
                ):
                    # Write an explicit empty graph block so that the empty
                    # named graph survives a parse round-trip. The default
                    # graph is still written as the default graph, i.e. it
                    # is omitted here when empty.
                    self.write(self.indent() + "\n%s {\n}\n" % self._graph_label(store))
                continue

            if self.default_context and store.identifier == self.default_context:
                self.write(self.indent() + "\n{")
            else:
                self.write(self.indent() + "\n%s {" % self._graph_label(store))

            self.depth += 1
            for subject in ordered_subjects:
                if self.isDone(subject):
                    continue
                if firstTime:
                    firstTime = False
                if self.statement(subject) and not firstTime:
                    self.write("\n")
            self.depth -= 1
            self.write("}\n")

        self.endDocument()
        stream.write("\n".encode("latin-1"))
