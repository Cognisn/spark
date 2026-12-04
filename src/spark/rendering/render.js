/**
 * Spark: the server-side render page's script (spark.rendering).
 *
 * The renderer calls SparkRender.draw(job) over the DevTools protocol with what the chat
 * page would draw for a saved image: a chart's ECharts option built by SPARK for export
 * (title on the theme's background, animation off), or a diagram's Mermaid source. It
 * draws the same way the page's Save as PNG does:
 *
 *   chart     echarts.init at the asked size, setOption(option), on the canvas renderer
 *             (the device pixel ratio is the asked scale)
 *   diagram   SparkDiagrams.render (strict security level, HTML labels off), framed with
 *             its title and caption by SparkDiagrams.exportSvg, shrunk to the asked
 *             width when it is wider (never enlarged)
 *
 * and answers the box to capture, or Mermaid's error. Nothing here loads anything.
 */
(function (root) {
  "use strict";

  const doc = root.document;

  function box(node) {
    const rect = node.getBoundingClientRect();
    return {
      x: rect.left,
      y: rect.top,
      width: rect.width,
      height: rect.height,
    };
  }

  // The bundled Inter faces, loaded before anything measures text.
  async function fontsReady() {
    if (!doc.fonts) return;
    await Promise.all(
      [400, 500, 600, 700].map((weight) =>
        doc.fonts.load(`${weight} 16px Inter`).catch(() => null),
      ),
    );
    await doc.fonts.ready;
  }

  function frame() {
    return new Promise((resolve) =>
      root.requestAnimationFrame(() => resolve()),
    );
  }

  async function chart(job) {
    const stage = doc.getElementById("stage");
    stage.style.width = `${job.width}px`;
    stage.style.height = `${job.height}px`;
    stage.style.background = job.payload.background;
    const instance = root.echarts.init(stage, null, {
      renderer: "canvas",
      width: job.width,
      height: job.height,
    });
    instance.setOption(job.payload.option);
    await frame();
    await frame();
    return box(stage);
  }

  async function diagram(job) {
    const scratch = doc.getElementById("scratch");
    const drawn = await root.SparkDiagrams.render(
      scratch,
      job.payload.source,
      job.payload.theme,
    );
    const text = root.SparkDiagrams.exportSvg(drawn, job.payload);
    scratch.textContent = "";
    // Parsed as SVG and adopted as nodes: the frame is never read as HTML.
    const parsed = new root.DOMParser().parseFromString(text, "image/svg+xml");
    const svg = doc.importNode(parsed.documentElement, true);
    const naturalWidth = Number(svg.getAttribute("width"));
    const naturalHeight = Number(svg.getAttribute("height"));
    if (naturalWidth > job.width) {
      svg.setAttribute("width", String(job.width));
      svg.setAttribute(
        "height",
        String(Math.round((naturalHeight * job.width) / naturalWidth)),
      );
    }
    svg.style.display = "block";
    const stage = doc.getElementById("stage");
    stage.textContent = "";
    stage.appendChild(svg);
    await frame();
    return box(svg);
  }

  async function draw(job) {
    try {
      await fontsReady();
      const area = job.kind === "chart" ? await chart(job) : await diagram(job);
      return { ok: true, box: area };
    } catch (err) {
      return {
        ok: false,
        error: String((err && err.message) || err || "it could not be drawn"),
      };
    }
  }

  root.SparkRender = { draw };
})(window);
