# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Registers the built-in classifiers."""
from typing import Any

from app.docintel.classify.embedding import EmbeddingClassifier
from app.docintel.classify.llm import LlmClassifier
from app.docintel.classify.local import LocalClassifier


def register(registry: Any) -> None:
    for classifier in (LlmClassifier(), EmbeddingClassifier(), LocalClassifier()):
        registry.register("classifier", classifier)
