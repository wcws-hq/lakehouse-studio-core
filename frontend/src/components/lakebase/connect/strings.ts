// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** The connection strings of the Connect panel. The password is always a placeholder, except in the one-time dialog that shows the new password. */

export const PASSWORD_PLACEHOLDER = "<password>";
export const CA_FILE_NAME = "lakebase-ca.pem";

export type Target = { host: string; port: number; database: string; user: string; sslmode: string; password?: string };
export type ConnectionString = { key: string; label: string; note?: string; value: string; multiline?: boolean };

const needsCa = (sslmode: string) => sslmode === "verify-full" || sslmode === "verify-ca";

/** Percent-encode a user name or password for use inside a URL. */
const enc = encodeURIComponent;

/** A libpq keyword value. A password someone chose may hold quotes, backslashes or `#`: those need single quotes with `\` and `'` escaped to survive the parser. */
const conninfoValue = (v: string) => (/^[A-Za-z0-9_.-]+$/.test(v) ? v : `'${v.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`);

export function connectionStrings(t: Target): ConnectionString[] {
  const password = t.password ?? PASSWORD_PLACEHOLDER;
  const ca = needsCa(t.sslmode) ? ` sslrootcert=${CA_FILE_NAME}` : "";
  const caQuery = needsCa(t.sslmode) ? `&sslrootcert=${CA_FILE_NAME}` : "";
  const conninfo = `host=${t.host} port=${t.port} dbname=${t.database} user=${t.user} sslmode=${t.sslmode}${ca}`;
  return [
    { key: "psql", label: "psql", note: "psql asks for the password, or reads PGPASSWORD.", value: `psql "${conninfo}"` },
    { key: "psycopg", label: "psycopg (conninfo)", value: `${conninfo} password=${t.password ? conninfoValue(password) : password}` },
    { key: "sqlalchemy", label: "SQLAlchemy", value: `postgresql+psycopg://${enc(t.user)}:${t.password ? enc(password) : password}@${t.host}:${t.port}/${t.database}?sslmode=${t.sslmode}${caQuery}` },
    { key: "jdbc", label: "JDBC", value: `jdbc:postgresql://${t.host}:${t.port}/${t.database}?user=${enc(t.user)}&password=${t.password ? enc(password) : password}&sslmode=${t.sslmode}${caQuery}` },
  ];
}

/** Field by field, for tools with a connection form (DBeaver, pgAdmin, DataGrip). */
export function formFields(t: Target): [string, string][] {
  const rows: [string, string][] = [["Host", t.host], ["Port", String(t.port)], ["Database", t.database], ["Username", t.user], ["Password", t.password ?? PASSWORD_PLACEHOLDER], ["SSL mode", t.sslmode]];
  if (needsCa(t.sslmode)) rows.push(["Root certificate", CA_FILE_NAME]);
  return rows;
}
