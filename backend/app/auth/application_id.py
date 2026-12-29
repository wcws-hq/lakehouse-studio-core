# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The application id of a service principal: what Databricks calls its client id (SCIM `applicationId`, the `service_principal_name` of a job, the OAuth client id).

It is a UUID derived from the principal's id, so it is stable, needs no column, and cannot be chosen or changed."""
import uuid

APPLICATION_ID_NAMESPACE = uuid.UUID("3f0c7a52-6a6e-5b0e-9d1f-2c4a8b7e1d90")


def application_id(pid: str) -> str:
    return str(uuid.uuid5(APPLICATION_ID_NAMESPACE, pid))
