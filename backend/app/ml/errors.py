# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Translate MLflow, engine and process errors into HTTP errors for sync route handlers."""
import functools
import re
from typing import Any, Callable

import httpx
from fastapi import HTTPException
from mlflow.exceptions import MlflowException

from app.engines import EngineError
from app.governance.rewrite import DataPolicyDenied
from app.ml.procs import ProcessError

_STATUS = {"RESOURCE_DOES_NOT_EXIST": 404, "RESOURCE_ALREADY_EXISTS": 409, "INVALID_PARAMETER_VALUE": 400,
           "BAD_REQUEST": 400, "INVALID_STATE": 409, "RESOURCE_CONFLICT": 409}
_UNREACHABLE = "A managed ML service is not answering. It restarts on the next request; try again in a few seconds."


def _plain(message: str) -> str:
    """MLflow REST errors read `CODE: text`, and sometimes carry the SQLAlchemy dump after the text; users need only the text."""
    text = re.sub(r"^[A-Z][A-Z_]+: ", "", re.split(r"\s*Error: \((?:raised|sqlite3)|\n\[SQL", message, maxsplit=1)[0].strip())
    if "UNIQUE constraint failed" in text:
        return "That name is already in use."
    return text


def translate(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except HTTPException:
            raise
        except MlflowException as e:
            code = e.error_code if isinstance(e.error_code, str) else str(e.error_code)
            if code == "INTERNAL_ERROR" and e.message.startswith("API request to ") and " failed with exception " in e.message:  # the client could not reach the server (died or restarting)
                raise HTTPException(status_code=503, detail=_UNREACHABLE) from e
            raise HTTPException(status_code=_STATUS.get(code, 500 if code == "INTERNAL_ERROR" else 400), detail=_plain(e.message)) from e
        except DataPolicyDenied as e:
            raise HTTPException(status_code=403, detail=str(e)) from e
        except EngineError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except ProcessError as e:
            raise HTTPException(status_code=503, detail=str(e)) from e
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            raise HTTPException(status_code=503, detail=_UNREACHABLE) from e
        except httpx.HTTPError as e:
            raise HTTPException(status_code=502, detail=f"upstream request failed: {e}") from e

    return wrapper
