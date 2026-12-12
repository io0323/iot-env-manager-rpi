// ダッシュボードの最新値カードの「直近24時間の小グラフ」。1分集約から描く。
// カードは5秒ごとに入れ替わるが、グラフの要素は hx-preserve で残り、描き直さない。
// 描くのは、開いたとき・新しいカードが出たとき・1分ごと（新しい集約ができる間隔）だけ。
"use strict";

(() => {
  const REDRAW_MS = 60_000;
  const root = document.getElementById("dashboard");
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const drawn = new WeakSet();
  let loading = false;

  function draw(element, line, range) {
    const empty = line === undefined || line.y.every((v) => v === null);
    element.classList.toggle("empty", empty);
    if (empty) return Plotly.purge(element);
    const axis = { visible: false, fixedrange: true };
    Plotly.react(
      element,
      [{
        type: "scatter", mode: "lines+markers", x: line.x, y: line.y, connectgaps: false,
        line: { color: css("--series-1"), width: 2 },
        marker: { size: 2 }, // 1点だけの区間も見えるように
      }],
      {
        height: 48, margin: { l: 0, r: 0, t: 4, b: 4 }, showlegend: false,
        paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)",
        xaxis: { ...axis, range }, yaxis: axis,
      },
      { staticPlot: true, responsive: true },
    );
  }

  async function load() {
    const elements = [...root.querySelectorAll(".spark")];
    if (loading || elements.length === 0) return;
    loading = true;
    try {
      const response = await fetch("/partials/sparklines", { headers: { "HX-Request": "true" } });
      if (!response.ok) return; // 401 は、5秒ごとの部分の更新がログインへ送る
      const data = await response.json();
      for (const element of elements) {
        if (!element.isConnected) continue;
        draw(element, data.series[element.dataset.series], [data.from, data.to]);
        drawn.add(element);
      }
    } catch {
      // 次の1分で試し直す
    } finally {
      loading = false;
    }
  }

  document.body.addEventListener("htmx:afterSettle", () => {
    if ([...root.querySelectorAll(".spark")].some((e) => !drawn.has(e))) load();
  });
  setInterval(load, REDRAW_MS);
  load();
})();
