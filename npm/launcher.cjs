#!/usr/bin/env node
const { spawn } = require("node:child_process");
const { statSync } = require("node:fs");
const { resolve } = require("node:path");

const wheel = resolve(process.env.BURNDIFF_WHEEL || "");
if (!wheel.endsWith(".whl") || !statSync(wheel, { throwIfNoEntry: false })?.isFile()) {
  console.error("Set BURNDIFF_WHEEL to a trusted local burndiff wheel.");
  process.exit(2);
}

const child = spawn("uvx", [
  "--offline", "--no-python-downloads", "--from", wheel, "burndiff", ...process.argv.slice(2),
], { stdio: "inherit" });
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => child.kill(signal));
}
child.on("error", () => {
  console.error("Cannot start uvx. Install uv and cache the wheel dependencies first.");
  process.exitCode = 1;
});
child.on("exit", (code, signal) => {
  process.exitCode = code ?? (signal === "SIGINT" ? 130 : 143);
});
