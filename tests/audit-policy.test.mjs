import { test } from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { classifyLinux } from "../scripts/audit-linux.mjs";
const known = {
  type: "diagnostic",
  fields: {
    severity: "error",
    code: "unsound",
    advisory: { id: "RUSTSEC-2024-0429", package: "glib" },
    graphs: [{ Krate: { name: "glib", version: "0.18.5" } }],
  },
};
const zbus = {
  type: "diagnostic",
  fields: {
    severity: "error",
    code: "vulnerability",
    advisory: { id: "RUSTSEC-2026-0724", package: "zbus" },
    graphs: [{ Krate: { name: "zbus", version: "5.19.0" } }],
  },
};
const report = (errors) =>
  [
    ...errors,
    { type: "summary", fields: { advisories: { errors: errors.length } } },
  ]
    .map((x) => JSON.stringify(x))
    .join("\n");
test("Linux exception is restricted to the reviewed unsoundness and absent Windows crate", () => {
  assert.match(
    classifyLinux(report([known]), 1, "tauri v2.11.5"),
    /REQUIRES REVIEW/,
  );
  assert.equal(classifyLinux(report([]), 0, ""), "PASS");
  assert.throws(() => classifyLinux(report([known]), 1, "glib v0.18.5"));
  for (const patch of [
    { code: "vulnerability" },
    { advisory: { id: "RUSTSEC-2099-0001", package: "glib" } },
    { graphs: [{ Krate: { name: "glib", version: "0.19.0" } }] },
  ])
    assert.throws(() =>
      classifyLinux(
        report([{ ...known, fields: { ...known.fields, ...patch } }]),
        1,
        "",
      ),
    );
  assert.throws(() => classifyLinux(report([known, known]), 1, ""));
  assert.throws(() => classifyLinux("not JSON", 1, ""));
  assert.throws(() => classifyLinux("", 1, ""));
  assert.throws(() => classifyLinux(report([]), 1, ""));
  assert.throws(() => classifyLinux(report([known]), null, ""));
});

test("zbus exception covers one Linux advisory and version, never Windows", async () => {
  for (const errors of [[zbus], [known, zbus], [zbus, known]])
    assert.match(
      classifyLinux(report(errors), 1, "tauri v2.12.5"),
      /REQUIRES REVIEW: .*zbus 5\.19\.0/,
    );
  assert.throws(() => classifyLinux(report([known, zbus]), 1, "zbus v5.19.0"));
  assert.throws(() => classifyLinux(report([zbus, zbus]), 1, ""));
  for (const patch of [
    { code: "unsound" },
    { advisory: { id: "RUSTSEC-2099-0001", package: "zbus" } },
    { graphs: [{ Krate: { name: "zbus", version: "5.20.0" } }] },
  ])
    assert.throws(() =>
      classifyLinux(
        report([known, { ...zbus, fields: { ...zbus.fields, ...patch } }]),
        1,
        "",
      ),
    );
  const deny = await readFile("deny.toml", "utf8");
  assert.doesNotMatch(deny, /RUSTSEC-/);
  for (const name of ["security", "release"]) {
    const source = await readFile(`.github/workflows/${name}.yml`, "utf8");
    assert.deepEqual(source.match(/--ignore \S+/g), [
      "--ignore RUSTSEC-2026-0724",
    ]);
  }
});
