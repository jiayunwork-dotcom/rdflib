"""
Scoped Dataset views
====================

A :class:`~rdflib.graph.Dataset` can hold both collaboration data and internal
material in different named graphs.  When sharing the dataset with
collaboration code you may want to hand over an object that can only see and
modify a fixed set of named graphs.  :meth:`~rdflib.graph.Dataset.scoped`
creates exactly that: a *scoped view*.

The example below uses the ``more_quads.trig`` test data, which contains
triples in the default graph and in the named graphs ``ex:g2`` and
``ex:g3``.

Run as a script to see the printed output, or read along for the individual
calls.
"""

from pathlib import Path

from rdflib import Dataset, URIRef
from rdflib.query import Result

# Locate the example data shipped with the repository.
DATA_FILE = (
    Path(__file__).parent.parent / "test" / "data" / "variants" / "more_quads.trig"
)

EX = "http://example.org/"
G2 = URIRef(EX + "g2")
G3 = URIRef(EX + "g3")
G4 = URIRef(EX + "g4")  # does not exist in the source data yet

dataset = Dataset()
dataset.parse(source=DATA_FILE, format="trig")

# A view that may only touch the collaboration graphs.  The identifiers
# are copied, so changing the list afterwards does not change the view.
# ex:g4 does not exist yet, but naming it here allows the view to create it.
graph_ids = [G2, G3, G4]
view = dataset.scoped(graph_ids)
graph_ids.append(URIRef(EX + "g5"))
assert view.graph_ids == (G2, G3, G4)

# ---------------------------------------------------------------------------
# Querying
# ---------------------------------------------------------------------------

# GRAPH ?g only binds to named graphs that are in the scope and currently
# exist: ex:g2 and ex:g3, never the default graph.
result: Result = view.query(
    """
    PREFIX ex: <http://example.org/>
    SELECT ?g ?s WHERE {
        GRAPH ?g { ?s ?p ?o }
    }
    ORDER BY ?g ?s
    """
)
print("Visible (graph, subject) pairs through the view:")
for row in result:
    print(" ", row.g, row.s)

# A pattern over the default graph matches nothing: the view's default graph
# is always empty, even if the underlying dataset uses default_union=True.
assert (
    list(view.query("PREFIX ex: <http://example.org/> SELECT ?s WHERE { ?s ?p ?o }"))
    == []
)

# The result is a consistent snapshot taken during the call.  Iterating a
# SELECT after the call returned never observes later changes, and the
# result can be iterated more than once.
rows = list(
    view.query(
        "PREFIX ex: <http://example.org/> SELECT ?s WHERE { GRAPH ex:g2 { ?s ?p ?o } }"
    )
)
assert len(rows) == 2

# ASK queries are supported as well.
can_see_g2 = view.query(
    "PREFIX ex: <http://example.org/> ASK { GRAPH ex:g2 { ?s ?p ?o } }"
)
assert bool(can_see_g2) is True

# ---------------------------------------------------------------------------
# Updating
# ---------------------------------------------------------------------------

# INSERT DATA may create a graph that is part of the scope but did not exist
# yet.
view.update(
    """
    PREFIX ex: <http://example.org/>
    INSERT DATA {
        GRAPH ex:g4 { ex:task42 ex:assignedTo ex:team }
    }
    """
)
assert G4 in {context.identifier for context in dataset.contexts()}

# WHERE-based updates can move data between scoped graphs.  INSERT and
# DELETE templates can share a single WHERE clause.
view.update(
    """
    PREFIX ex: <http://example.org/>
    DELETE { GRAPH ?g { ?s ?p ?o } }
    INSERT { GRAPH ?g { ?s ex:archivedAt ?o } }
    WHERE {
        GRAPH ?g { ?s ?p ?o }
        FILTER(?p = ex:p20)
    }
    """
)
archived = list(
    view.query(
        """
        PREFIX ex: <http://example.org/>
        SELECT ?s WHERE {
            GRAPH ex:g2 { ?s ex:archivedAt ?o }
        }
        """
    )
)
assert len(archived) == 1

# Writes to the default graph, to graphs outside the scope or to graphs not
# named by a URIRef are refused.  Direct use of the dataset is unaffected.
try:
    view.update(
        "PREFIX ex: <http://example.org/> "
        "INSERT DATA { GRAPH ex:secret { ex:leak ex:p ex:o } }"
    )
except PermissionError as error:
    print("Refused write outside the scope:", error)

try:
    view.update("PREFIX ex: <http://example.org/> INSERT DATA { ex:leak ex:p ex:o }")
except PermissionError as error:
    print("Refused write to the default graph:", error)

# If any statement of a batch fails, none of the batch's changes remain.
before = sorted(dataset.quads((None, None, None, None)))
try:
    view.update(
        """
        PREFIX ex: <http://example.org/>
        INSERT DATA { GRAPH ex:g2 { ex:first ex:p ex:o } } ;
        INSERT DATA { GRAPH ex:secret { ex:second ex:p ex:o } }
        """
    )
except PermissionError:
    pass
assert sorted(dataset.quads((None, None, None, None))) == before

# The dataset itself still has unrestricted access to every graph.
dataset.update(
    "PREFIX ex: <http://example.org/> "
    "INSERT DATA { GRAPH ex:secret { ex:internal ex:p ex:o } }"
)
secret_rows = view.query(
    "PREFIX ex: <http://example.org/> SELECT ?g WHERE { GRAPH ?g { ?s ?p ?o } }"
)
assert URIRef(EX + "secret") not in {row.g for row in secret_rows}
print("Done.")
