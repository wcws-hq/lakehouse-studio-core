# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Server-sent-event streams: record the exception that ends one (a client that went away is not an error and never reaches here)."""
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from app import diagnostics


async def recorded(stream: str, frames: AsyncGenerator[str, None]) -> AsyncIterator[str]:
    """`frames` unchanged, but an exception that ends it is captured as `sse:<stream>` (inside the request, so as a server failure) and raised again.
    A closed connection cancels the generator (`CancelledError`, `GeneratorExit`: not `Exception`), so it passes through untouched, and `frames` is closed with it."""
    async with aclosing(frames):
        try:
            async for frame in frames:
                yield frame
        except Exception as e:  # noqa: BLE001 - recorded, then raised again for the server to end the response
            diagnostics.capture("server", e, source=f"sse:{stream}")
            raise
