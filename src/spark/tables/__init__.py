"""Tables the model makes, filled and drawn by SPARK (TB2 to TB12).

* :mod:`spark.tables.schema`: the table definition's closed vocabulary and its limits.
* :mod:`spark.tables.validate`: checking a definition.
* :mod:`spark.tables.cells`: values coerced to a column's cell type.
* :mod:`spark.tables.results`: rows from an earlier tool result of the conversation.
* :mod:`spark.tables.snapshot`: the rows filled from the definition's source.
* :mod:`spark.tables.artefact`: a table as a stored file.
* :mod:`spark.tables.view`: sort, filter and paging on the server.
* :mod:`spark.tables.export`: CSV and Excel downloads with no formula cells.
* :mod:`spark.tables.buttons`: buttons in rows and over several rows (TB4 to TB12).

The tool is :mod:`spark.tools.tables` (``create_table``); the page reads
``GET /tables/api/<file id>/page`` and ``/export`` (:mod:`spark.web.endpoints.tables`).
"""

from __future__ import annotations

from spark.tables.schema import CELL_TYPES, LIMITS, describe
from spark.tables.validate import TableRefused

__all__ = ["CELL_TYPES", "LIMITS", "TableRefused", "describe"]
