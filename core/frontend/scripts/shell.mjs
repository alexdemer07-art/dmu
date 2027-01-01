import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";

// Include split chunks (including fonts), never API responses or audio.
const files = readdirSync("out", { recursive: true, withFileTypes: true })
  .filter(
    (f) =>
      f.isFile() &&
      /\.(js|css|woff2|png|svg|webmanifest)$/.test(f.name) &&
      f.name !== "sw.js",
  )
  .map((f) => (f.parentPath + "/" + f.name).replaceAll("\\", "/").slice(3))
  .sort();
const shell = ["/", "/index.html", ...files];
const hash = createHash("sha256");
const worker = readFileSync("scripts/worker.js", "utf8");
hash.update(worker);
for (const path of shell.slice(1))
  hash.update(path).update(readFileSync("out" + path));
writeFileSync(
  "out/sw.js",
  "const VERSION = 'dmu-shell-" +
    hash.digest("hex").slice(0, 16) +
    "';\nconst SHELL = " +
    JSON.stringify(shell) +
    ";\n" +
    worker,
);
