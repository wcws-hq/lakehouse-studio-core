# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registers every built-in engine. Each engine package exposes `register(registry)`; adding a built-in is one line here, adding a third-party engine needs no change
to this file (see `app.docintel.registry` for entry points and `LAKEHOUSE_DOCINTEL_PLUGINS`)."""
from typing import Any


def register_all(registry: Any) -> None:
    from app.docintel.classify import builtin as classify
    from app.docintel.decide import builtin as decide
    from app.docintel.extract import builtin as extract
    from app.docintel.models_adapter import GatewayModelAdapter
    from app.docintel.parse import builtin as parse

    registry.register("model_adapter", GatewayModelAdapter())
    parse.register(registry)
    extract.register(registry)
    classify.register(registry)
    decide.register(registry)
