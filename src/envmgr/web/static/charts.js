// /charts：選んだチャネルと期間のデータを取り、Plotly で描く。
// 粒度の選択、線の切れ目、故障の点の分離はサーバー側（domain/series.py）で済んでいる。
// 単位の違うチャネルは縦軸を共有させず、単位ごとに段を分ける。
"use strict";

(() => {
  const form = document.getElementById("chart-form");
  const chart = document.getElementById("chart");
  const message = document.getElementById("chart-message");
  const summary = document.getElementById("chart-summary");
  const maxSeries = Number(form.dataset.maxSeries);
  const slots = new Map(); // チャネル → 色の番号。選んでいる間は、ほかを足し引きしても変えない
  let latest = 0;

  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const selected = () => [...form.querySelectorAll("input[name=series]:checked")].map((e) => e.value);
  const number = (v) => (v === null ? "—" : Number(v.toPrecision(5)).toString());

  function show(text) {
    message.textContent = text;
    message.hidden = text === "";
  }

  function assignSlots(ids) {
    for (const id of [...slots.keys()]) if (!ids.includes(id)) slots.delete(id);
    for (const id of ids) {
      if (slots.has(id)) continue;
      const used = new Set(slots.values());
      let slot = 1;
      while (used.has(slot)) slot += 1;
      slots.set(id, slot);
    }
  }

  function draw(data) {
    const units = [...new Set(data.series.map((s) => s.unit))];
    const height = 300 * units.length;
    const layout = {
      height: height + 80,
      margin: { l: 56, r: 12, t: 12, b: 40 },
      paper_bgcolor: css("--surface"),
      plot_bgcolor: css("--surface"),
      font: { color: css("--text") },
      hovermode: "x unified",
      hoverlabel: { bgcolor: css("--surface"), font: { color: css("--text") } },
      showlegend: true,
      legend: { orientation: "h", y: -0.15 / units.length, yanchor: "top" },
      xaxis: { range: [data.from, data.to], gridcolor: css("--line"), anchor: units.length > 1 ? `y${units.length}` : "y" },
    };
    const gap = units.length > 1 ? 0.06 : 0;
    const size = (1 - gap * (units.length - 1)) / units.length;
    units.forEach((unit, i) => {
      const top = 1 - i * (size + gap);
      layout[i === 0 ? "yaxis" : `yaxis${i + 1}`] = {
        domain: [Math.max(0, top - size), top],
        title: { text: unit },
        gridcolor: css("--line"),
        zeroline: false,
      };
    });
    const traces = [];
    for (const s of data.series) {
      const axis = units.indexOf(s.unit);
      const yaxis = axis === 0 ? "y" : `y${axis + 1}`;
      traces.push({
        type: "scatter", mode: "lines+markers", name: s.id, x: s.x, y: s.y, yaxis, connectgaps: false,
        line: { color: css(`--series-${slots.get(s.id)}`), width: 2 },
        // 線を切ったあとに1点だけ残る値も見えるよう、小さい印を付ける
        marker: { size: 3 },
      });
      if (s.fault_x.length > 0) {
        traces.push({
          type: "scatter", mode: "markers", x: s.fault_x, y: s.fault_y, yaxis,
          name: data.resolution === "raw" ? `${s.id} センサー故障` : `${s.id} 故障を含む区間`,
          marker: { color: css("--fault"), symbol: "x", size: 9 },
        });
      }
    }
    Plotly.react(chart, traces, layout, { responsive: true, displaylogo: false });

    const body = summary.tBodies[0];
    body.replaceChildren(
      ...data.series.map((s) => {
        const row = document.createElement("tr");
        const cells = [`${s.id}（${s.unit}）`, number(s.mean), number(s.min), number(s.max), s.count, s.fault_count];
        for (const text of cells) row.insertCell().textContent = text;
        return row;
      }),
    );
    summary.hidden = data.series.length === 0;
  }

  async function load() {
    const ids = selected();
    if (ids.length === 0) return show("チャネルを選んでください");
    if (ids.length > maxSeries) return show(`チャネルは${maxSeries}つまで選べます`);
    assignSlots(ids);
    const call = ++latest;
    show("読み込み中…");
    try {
      const response = await fetch(`/partials/charts/data?${new URLSearchParams(new FormData(form))}`, {
        headers: { "HX-Request": "true" }, // ログインが切れていたら 401（画面の移動はここで行う）
      });
      if (response.status === 401) return void location.assign("/login?next=/charts");
      const data = await response.json();
      if (call !== latest) return; // あとから押した表示が優先
      if (!response.ok) return show(data.detail || "データを読み込めませんでした");
      draw(data);
      const names = { raw: "生の値", "1m": "1分平均", "1h": "1時間平均" };
      const empty = data.series.every((s) => s.x.length === 0);
      show(empty ? "この期間のデータはありません" : `粒度：${names[data.resolution]}`);
    } catch {
      if (call === latest) show("データを読み込めませんでした");
    }
  }

  function toggleCustom() {
    const custom = form.elements.range.value === "custom";
    for (const e of form.querySelectorAll("[data-custom]")) e.hidden = !custom;
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    load();
  });
  form.elements.range.addEventListener("change", toggleCustom);
  toggleCustom();
  if (selected().length > 0) load();
})();
