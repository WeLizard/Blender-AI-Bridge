# SPDX-License-Identifier: GPL-3.0-or-later
"""Canonical integer batches for quantized finite Blender numeric evidence."""

MAX_BULK_VALUES = 30_000_000


def read_floats(collection, attribute, width):
    """Flat float array of collection[i].attribute: one foreach_get on RNA collections,
    a Python walk for plain sequences (test doubles)."""
    import numpy as np
    count = len(collection)
    if count * width <= MAX_BULK_VALUES and hasattr(collection, "foreach_get"):
        values = np.empty(count * width, dtype=np.float32)
        collection.foreach_get(attribute, values)
        return values
    return np.array([float(value) for item in collection for value in getattr(item, attribute)], dtype=np.float64)


def quantized_bytes(values):
    """Values quantized to 1e-5 as float64 bytes. Distinct finite float32 inputs stay distinct
    (float64 keeps their precision after scaling); -0.0 is folded into 0.0."""
    import numpy as np
    scaled = np.round(np.asarray(values, dtype=np.float64) * 100000.0) + 0.0
    return b"quantized-f64-v3\0" + scaled.tobytes() + b"\0"


def _hash_quantized(digest, items):
    # Blender float32 coordinates quantized at 1e-5 need up to 145 bits.
    # Delimited integer lists preserve order/boundaries without fixed-width loss.
    digest.update(b"quantized-integers-v2\0")
    digest.update(str(list(items)).encode("ascii"))
    digest.update(b"\0")
