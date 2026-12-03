const css = getComputedStyle(document.documentElement);
const col = n => css.getPropertyValue(n).trim();
Chart.defaults.color = col("--muted");
Chart.defaults.borderColor = col("--line");
const base = { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } } };

function bars(id, labels, values) {
  new Chart(document.getElementById(id), {
    type: "bar", options: base,
    data: { labels, datasets: [{ data: values, borderRadius: 3,
      backgroundColor: values.map(v => (v >= 0 ? col("--pos") : col("--neg"))) }] },
  });
}

function line(id, labels, values) {
  new Chart(document.getElementById(id), {
    type: "line", options: { ...base, scales: { x: { ticks: { maxTicksLimit: 6 } } } },
    data: { labels, datasets: [{ data: values, borderColor: col("--accent"), backgroundColor: col("--accent") + "22",
      fill: true, tension: 0.25, pointRadius: values.length > 40 ? 0 : 3 }] },
  });
}
