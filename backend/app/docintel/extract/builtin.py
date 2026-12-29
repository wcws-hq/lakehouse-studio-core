# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registers the built-in extractors."""
from typing import Any

from app.docintel.extract.llm import LlmExtractor
from app.docintel.extract.rules import RulesExtractor


def register(registry: Any) -> None:
    registry.register("extractor", RulesExtractor())
    registry.register("extractor", LlmExtractor())
