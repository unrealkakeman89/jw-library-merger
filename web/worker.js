// Runs the Python merger off the main thread, so the page stays responsive.
import { loadPyodide } from "./pyodide/pyodide.mjs";

// Unpacked size of everything in pyodide/ that is fetched, for the progress bar
const TOTAL = 12_260_000;
let received = 0;

const plainFetch = self.fetch.bind(self);
self.fetch = async (...args) => {
  const response = await plainFetch(...args);
  if (!response.ok || !response.body) return response;
  const count = new TransformStream({
    transform(chunk, controller) {
      received += chunk.byteLength;
      postMessage({ type: "progress", part: Math.min(received / TOTAL, 1) });
      controller.enqueue(chunk);
    },
  });
  const { status, headers } = response;
  return new Response(response.body.pipeThrough(count), { status, headers });
};

const PYTHON = `
import json, tempfile
from pathlib import Path
from jw_library_merger.archive import Backup, MergeError
from jw_library_merger.merge import merge_backups

def merge(target):
    first, second = (next(Path(folder).iterdir()) for folder in ("/first", "/second"))
    try:
        with Backup(first) as a, Backup(second) as b, tempfile.TemporaryDirectory() as work_dir:
            report = merge_backups(a, b, Path(target), work_dir)
    except MergeError as error:
        return json.dumps({"error": str(error)})
    report.base, report.other = Path(report.base).name, Path(report.other).name
    return json.dumps({
        "base": report.base,
        "added": list(report.added.items()),
        "conflicts": [vars(conflict) for conflict in report.conflicts],
        "warnings": list(dict.fromkeys(report.warnings)),
        "text": report.text(),
    })

merge
`;

async function start() {
  const response = await plainFetch(new URL("./merger.json", import.meta.url));
  if (!response.ok) throw new Error(`merger.json: ${response.status}`);
  const sources = await response.json();
  const python = await loadPyodide({ indexURL: new URL("./pyodide/", import.meta.url).href });
  python.FS.mkdirTree("/app/jw_library_merger");
  for (const [name, source] of Object.entries(sources)) {
    python.FS.writeFile(`/app/jw_library_merger/${name}`, source);
  }
  for (const folder of ["/first", "/second"]) python.FS.mkdir(folder);
  python.runPython("import sys; sys.path.insert(0, '/app')");
  return { python, merge: python.runPython(PYTHON) };
}

const ready = start();
ready.then(
  () => postMessage({ type: "ready" }),
  (error) => postMessage({ type: "broken", message: String(error) }),
);

self.onmessage = async ({ data: { files } }) => {
  const { python, merge } = await ready;
  const { FS } = python;
  const folders = ["/first", "/second"];
  const target = "/tmp/merged.jwlibrary";
  const mounted = [];
  try {
    // Mounted files are read piece by piece, so large backups do not fill the memory twice.
    folders.forEach((folder, i) => {
      FS.mount(FS.filesystems.WORKERFS, { files: [files[i]] }, folder);
      mounted.push(folder);
    });
    const result = JSON.parse(merge(target));
    if (result.error) return postMessage({ type: "refused", message: result.error });
    const bytes = FS.readFile(target);
    FS.unlink(target);
    postMessage({ type: "merged", result, bytes }, [bytes.buffer]);
  } catch (error) {
    postMessage({ type: "failed", message: String(error).trim().split("\n").at(-1) });
  } finally {
    mounted.forEach((folder) => FS.unmount(folder));
  }
};
