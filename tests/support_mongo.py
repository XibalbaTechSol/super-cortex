"""Shared helpers for the MongoDB contract tests (not a test module)."""

from __future__ import annotations

from pymongo import DeleteOne, UpdateOne


class BulkCompatCollection:
    """Apply bulk operations one by one and record each batch.

    mongomock's bulk builder predates the pymongo operation objects it is
    handed (it rejects the ``sort`` kwarg), so tests apply them through the
    regular collection methods while still proving the store issues a single
    bulk write per leaf update.
    """

    def __init__(self, inner) -> None:
        self.inner = inner
        self.batches: list[int] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def bulk_write(self, operations, **kwargs):
        self.batches.append(len(operations))
        for operation in operations:
            if isinstance(operation, DeleteOne):
                self.inner.delete_one(operation._filter)
            elif isinstance(operation, UpdateOne):
                self.inner.update_one(operation._filter, operation._doc, upsert=operation._upsert)
            else:  # pragma: no cover - the store only emits the two above
                raise TypeError(f"unsupported bulk operation: {type(operation)}")
        return None
