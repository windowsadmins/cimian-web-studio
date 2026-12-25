// Starts the studio on a fresh copy of the fixture repository for the browser tests.
// A script rather than a shell line so that it also runs on Windows.
import { spawn } from "node:child_process";
import { cpSync, mkdirSync, rmSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../..", import.meta.url));
process.chdir(root);
rmSync("web/test-results/repo", { recursive: true, force: true });
rmSync("web/test-results/state", { recursive: true, force: true });
mkdirSync("web/test-results", { recursive: true });
cpSync("tests/fixtures/repo", "web/test-results/repo", { recursive: true });

// Run through python: Windows application control can refuse the cwsctl launcher.
const code = "from cimian_web_studio.cli import main; main()";
const studio = spawn(
  "uv",
  ["run", "python", "-c", code, "serve", "--port", process.argv[2], "--config", "tests/fixtures/e2e.toml"],
  { stdio: "inherit" },
);
studio.on("exit", (status) => process.exit(status ?? 1));
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => studio.kill(signal));
