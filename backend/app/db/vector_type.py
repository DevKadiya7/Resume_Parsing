"""Portable fixed-dimension vector column type.

PostgreSQL (production): a real pgvector `vector(N)` column, which supports
the `<=>` cosine-distance operator and HNSW indexes.

SQLite (the automated test suite): a JSON-encoded list in a TEXT column. It
cannot do similarity search in SQL, so the repository computes it in Python
there. This exists only so the model can be created and exercised without a
PostgreSQL server; it is never a production path, and PostgreSQL-specific
behaviour is verified separately against a real pgvector database.
"""

import json
import math
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine


class PortableVector(TypeDecorator):
    """`vector(dimensions)` on PostgreSQL, JSON text elsewhere."""

    impl = Text
    cache_ok = True

    def __init__(self, dimensions: int) -> None:
        super().__init__()
        self.dimensions = dimensions

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(self.dimensions))
        return dialect.type_descriptor(Text())

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return None
        values = [float(x) for x in value]
        if len(values) != self.dimensions:
            raise ValueError(f"expected {self.dimensions} dimensions, got {len(values)}")
        if not all(math.isfinite(x) for x in values):
            raise ValueError("embedding contains non-finite values")
        if dialect.name == "postgresql":
            return values  # pgvector's own bind processor serialises it
        return json.dumps(values)

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        if value is None:
            return None
        if dialect.name == "postgresql":
            return [float(x) for x in value]
        return [float(x) for x in json.loads(value)]
