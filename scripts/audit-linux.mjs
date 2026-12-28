import { spawnSync } from "node:child_process";
import { pathToFileURL } from "node:url";

// Windows-beta exceptions, not approval to distribute Linux binaries.
// Fail closed on every other advisory, version, tool error or malformed result.
const reviewed = [
  {
    code: "unsound",
    id: "RUSTSEC-2024-0429",
    package: "glib",
    version: "0.18.5",
  },
  {
    // Fixed in zbus 6.9.0; the Tauri plugins still require zbus 5.
    code: "vulnerability",
    id: "RUSTSEC-2026-0724",
    package: "zbus",
    version: "5.19.0",
  },
];

export function classifyLinux(output, status, windowsTree) {
  const rows = output.trim().split(/\r?\n/).filter(Boolean).map(JSON.parse);
  const summary = rows.find((r) => r.type === "summary")?.fields?.advisories;
  const errors = rows.filter((r) => r.fields?.severity === "error");
  if (!summary || summary.errors !== errors.length || ![0, 1].includes(status))
    throw new Error("Incomplete Linux audit; review tool output.");
  if (status === 0 && errors.length === 0) return "PASS";
  if (status !== 1 || errors.length === 0)
    throw new Error("Inconsistent Linux audit result.");
  const found = errors.map(({ fields: f }) => {
    const match = reviewed.find(
      (known) =>
        f.code === known.code &&
        f.advisory?.id === known.id &&
        f.advisory?.package === known.package &&
        f.graphs?.length === 1 &&
        f.graphs[0].Krate?.name === known.package &&
        f.graphs[0].Krate?.version === known.version,
    );
    if (!match)
      throw new Error("Unreviewed Linux advisory; update dependency analysis.");
    if (new RegExp(`\\b${match.package} v`).test(windowsTree))
      throw new Error(`${match.package} is reachable from Windows.`);
    return match;
  });
  if (new Set(found).size !== found.length)
    throw new Error("Duplicate Linux advisory; review tool output.");
  const list = found.map((k) => `${k.package} ${k.version} / ${k.id}`);
  return `REQUIRES REVIEW: Linux ${list.join(", ")}. Absent from Windows; Linux release blocked pending review/fix.`;
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const tree = spawnSync(
    "cargo",
    [
      "tree",
      "--locked",
      "--manifest-path",
      "src-tauri/Cargo.toml",
      "--target",
      "x86_64-pc-windows-msvc",
      "--edges",
      "normal,build,dev",
    ],
    { encoding: "utf8", maxBuffer: 20e6 },
  );
  if (tree.error || tree.status !== 0)
    throw new Error("Windows dependency graph unavailable.");
  const result = spawnSync(
    "cargo",
    [
      "deny",
      "--format",
      "json",
      "--manifest-path",
      "src-tauri/Cargo.toml",
      "--config",
      "deny.toml",
      "--target",
      "x86_64-unknown-linux-gnu",
      "--locked",
      "check",
      "advisories",
    ],
    { encoding: "utf8", maxBuffer: 20e6 },
  );
  if (result.error) throw result.error;
  process.stdout.write(result.stdout);
  process.stderr.write(result.stderr);
  const classification = classifyLinux(
    result.stderr,
    result.status,
    tree.stdout,
  );
  console.log(classification);
  if (process.env.GITHUB_ACTIONS && classification !== "PASS")
    console.log(
      `::warning title=Linux release requires review::${classification}`,
    );
}
