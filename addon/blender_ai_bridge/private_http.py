# SPDX-License-Identifier: GPL-3.0-or-later
"""Closed HTTP-only secret delivery. Nothing here is registered as an ordinary tool."""
class PrivateDelivery:
    def __init__(self, leases):
        self.__leases = leases

    def attach(self, response, principal, *, acquire_nonce=None, write_context=None, successful_write=False):
        if not isinstance(response, dict) or 'error' in response:
            return response
        secret = None
        if acquire_nonce is not None:
            secret = self.__leases.private_delivery(principal, acquire_nonce)
        elif successful_write and write_context:
            secret = self.__leases.private_after_write(principal, write_context)
        if secret is None:
            return response
        # This envelope is written by Handler directly; never returned by execution.Call.
        return {**response, '_bridge_private': {'write_context': secret}}
