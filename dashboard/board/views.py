import re
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render

from . import data, mdlite


def health(request):
    return HttpResponse("ok", content_type="text/plain")


def _page(request, template, build):
    f = data.parse_filters(request.GET)
    ctx = {"f": f, "periods": list(data.PERIODS), "page": template}
    try:
        ctx["versions"] = data.versions()
        ctx.update(build(f))
    except data.NoDatabase as exc:
        ctx["nodb"] = str(exc)
    return render(request, f"board/{template}.html", ctx)


def overview(request):
    def build(f):
        rows = data.closed_trades(f)
        el, ev = data.equity_series(rows)
        dl, dv = data.daily_pnl(rows)
        sym = data.group(rows, lambda r: r["symbol"])
        return {
            "s": data.summary(rows), "open": data.open_trades(), "recent": rows[-8:][::-1],
            "charts": {"equity": {"labels": el, "values": ev}, "daily": {"labels": dl, "values": dv},
                       "symbols": {"labels": [g["key"] for g in sym], "values": [round(g["pnl"], 2) for g in sym]}},
        }
    return _page(request, "overview", build)


def trades(request):
    def build(f):
        rows = data.closed_trades(f)
        sym = request.GET.get("symbol", "")
        shown = [r for r in rows if not sym or r["symbol"] == sym]
        return {"rows": shown[::-1][:300], "symbols": sorted({r["symbol"] for r in rows}), "sym": sym,
                "count": len(shown)}
    return _page(request, "trades", build)


def breakdown(request):
    def build(f):
        rows = data.closed_trades(f)
        specs = [("Symbol", lambda r: r["symbol"]), ("Strategy", lambda r: r["strategy_tag"]),
                 ("Session (UTC)", lambda r: r["session"]), ("Regime", lambda r: r["regime"]),
                 ("News bias", lambda r: r["news_bias"]), ("LLM sentiment", data.sentiment_bucket),
                 ("BTC trend", lambda r: r["btc_trend"]), ("Exit reason", lambda r: r["exit_reason"])]
        sections, charts = [], {}
        for i, (title, key) in enumerate(specs):
            g = data.group(rows, key)
            sections.append({"title": title, "rows": g, "cid": f"c{i}"})
            charts[f"c{i}"] = {"labels": [x["key"] for x in g], "values": [round(x["pnl"], 2) for x in g]}
        return {"sections": sections, "charts": charts, "n": len(rows)}
    return _page(request, "breakdown", build)


def missed(request):
    return _page(request, "missed", data.missed)


def _report_files():
    d = Path(settings.REPORT_DIR)
    return sorted(d.glob("*.md"), reverse=True) if d.is_dir() else []


def reports(request):
    return render(request, "board/reports.html", {"page": "reports", "files": [p.stem for p in _report_files()]})


def report_view(request, name):
    if not re.fullmatch(r"[\w.-]+", name):
        raise Http404
    path = Path(settings.REPORT_DIR) / f"{name}.md"
    if not path.is_file():
        raise Http404
    return render(request, "board/report.html", {"page": "reports", "name": name,
                                                  "html": mdlite.render(path.read_text(encoding="utf-8"))})
