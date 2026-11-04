# SPDX-License-Identifier: GPL-3.0-or-later
"""Canonical integer batches for quantized finite Blender numeric evidence."""

def _hash_quantized(digest, items):
    # Blender float32 coordinates quantized at 1e-5 need up to 145 bits.
    # Delimited integer lists preserve order/boundaries without fixed-width loss.
    digest.update(b"quantized-integers-v2\0")
    digest.update(str(list(items)).encode("ascii"))
    digest.update(b"\0")
