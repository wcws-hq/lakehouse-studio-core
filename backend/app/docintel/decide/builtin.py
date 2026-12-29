# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registers the built-in decision engine and the action handlers."""
from typing import Any

from app.docintel.decide.actions import HANDLERS
from app.docintel.decide.engine import RuleDecisionEngine


def register(registry: Any) -> None:
    registry.register("decision", RuleDecisionEngine())
    for handler in HANDLERS:
        registry.register("action", handler())
