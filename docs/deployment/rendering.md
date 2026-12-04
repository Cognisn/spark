# Rendering Charts and Diagrams

Charts and Mermaid diagrams are drawn in the browser in the chat page. Documents Spark
writes (Word and PowerPoint) need them as images, so Spark also draws them on the server:
`spark.rendering` starts a headless Chromium, draws the chart or diagram exactly as the
page's **Save as PNG** does (the same bundled ECharts and Mermaid, Spark's theme, the title
and caption), and keeps the PNG. Nothing is fetched from anywhere and the browser is
stopped after each image.

## The browser

| Where Spark runs | Browser |
|---|---|
| The container image | Chromium's headless shell from the image's Debian release (`chromium-headless-shell`), installed at `/usr/bin/chromium-headless-shell`; the image sets `SPARK__RENDERING__BROWSER` to it. DejaVu Sans is installed as the fallback font; the charts' own font, Inter, ships with Spark. |
| Personal mode | An installed Chrome, Chromium or Edge, found in the usual places for the platform (the `PATH`, `/usr/bin` and `/opt/google/chrome` on Linux, `/Applications` on macOS, `Program Files` and the user's `AppData\Local` on Windows), or the one `rendering.browser` names. |

With no browser, rendering reports a clear reason ("Charts and diagrams are rendered with a
browser, and none was found: install Chrome, Chromium or Edge, or set rendering.browser to
the path of one.") and nothing else in Spark is affected; a configured path that does not
exist is reported the same way.

Chromium adds about 560 MB to the image (the headless shell and the libraries it needs,
Mesa among them). Rebuilding the image picks up Debian's current Chromium security
update; `deploy/check-image.sh` prints the version each build carries.

## Settings

```yaml
rendering:
  browser: /usr/bin/chromium-headless-shell   # a path; otherwise an installed one is found
  sandbox: true                               # the browser's own sandbox (the image sets false)
  time_limit: 30                              # seconds for one image, start to finish
```

The same as `SPARK__RENDERING__BROWSER`, `SPARK__RENDERING__SANDBOX` and
`SPARK__RENDERING__TIME_LIMIT`.

## How the browser is confined

Each image gets a new browser, with a fresh profile in a throwaway folder under `/tmp`,
which is removed afterwards. The browser and every helper process it starts run in a
process group of their own and are stopped together, whether the image was made, failed
or ran out of time.

- **Its own user, never root.** It runs as the user Spark runs as: `spark` (uid 10001) in
  the image. Spark refuses to start a browser as root.
- **Nothing reaches the network.** Every request the browser makes is intercepted and
  answered only with Spark's own render page and its bundled scripts and font, or refused.
  Behind that, the browser resolves no name at all, a request that escaped the
  interception would go to a proxy that does not exist (loopback included), and the
  page's Content Security Policy allows no connection, frame, worker or form. New windows
  are blocked.
- **Only Spark's content.** The page draws only the ECharts option Spark built from a
  validated chart definition, or a diagram's validated Mermaid source, with Mermaid at its
  strict security level and HTML labels off (Spark's one Mermaid configuration). The model
  never writes code that runs there.
- **No extensions, no background services.** Extensions, sync, component updates,
  background networking, crash reporting and the first-run pages are off.
- **None of Spark's environment.** The browser inherits only a few variables (`PATH`, the
  locale, the time zone, font settings); no secret, credential or `SPARK__` setting
  reaches it. Its home and caches are its throwaway folder.
- **Limits.** A time limit for the whole image (`rendering.time_limit`, 30 seconds by
  default): past it the browser is stopped and the render reports it. A size limit:
  at most 40 million pixels and 32 MB of PNG per image. At most two images are rendered
  at once in each Spark process.
- **The DevTools connection** that drives the browser listens on a free port of the
  loopback address only, for the few seconds the browser runs.

### The sandbox in the container

Chromium's own sandbox needs Linux user namespaces, which a container running with the
[hardening controls](container-hardening.md) (no capabilities, no new privileges, Docker's
seccomp profile) cannot create. The image therefore sets `SPARK__RENDERING__SANDBOX=false`
and the container confines the browser instead, together with the controls above.
Do not loosen the container (`seccomp=unconfined`, added capabilities) to bring the
sandbox back: that weakens every process in it. Outside a container, leave
`rendering.sandbox` at its default, `true`.

### Memory and `/tmp`

A render holds a browser in memory while it runs (a few seconds), and a few MB in `/tmp`
for its profile; allow for two at once in each process when sizing a container's memory. The `/tmp` sizes in the deploy files (256 MiB for the worker,
2 GiB for web) leave room for it. Chromium is told not to use `/dev/shm`, which Docker
keeps small.

## Checking it

`deploy/check-image.sh` (run by the wave gate on every image build) checks that the browser
named by `SPARK__RENDERING__BROWSER` is installed and runs, and renders a chart and a
diagram inside the image with `--network none`, a read-only root, no capabilities, no new
privileges and a `noexec` `/tmp`, confirming the browser ran as uid 10001.

On a personal installation, `python -c "from spark.rendering import find_browser;
print(find_browser(None))"` prints the browser Spark would use, or the reason there is none.
