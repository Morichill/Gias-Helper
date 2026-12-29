"""Автономная карточка продавца. Цитаты из документов всегда экранируются."""

import re
import tempfile
from collections import defaultdict
from datetime import datetime
from html import escape as h
from pathlib import Path

from app.core.config import MINSK

from .advisor import short_money
from .models import Evidence, Position, Report
from .rules import LABELS

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#193044;font:16px/1.53 'Segoe UI',sans-serif}
main{width:min(1170px,94%);margin:28px auto 70px}
header{background:#11304a;color:#fff;border-radius:16px;padding:32px;display:grid;grid-template-columns:1fr 146px;gap:12px}
h1{font-size:clamp(23px,3vw,34px);line-height:1.2;max-width:860px;margin:12px 0 24px}h2{font-size:22px;margin:0 0 14px}
header a,.over{color:#8ce4d0}.over{letter-spacing:1.4px;font-size:13px;font-weight:650}header p{margin:6px 0}
.score{text-align:center;align-self:start;border:1px solid #6c98a9;border-radius:12px;padding:12px;font-size:13px}
.score b{display:block;color:#a6f0cf;font-size:48px;line-height:1.2}
section{margin:16px 0;background:white;border-radius:12px;padding:24px;border:1px solid #dde4ea}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.grid section{margin:0}
thead{background:#e8f2f4}table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:10px;vertical-align:top;border-bottom:1px solid #e1e9ed}th{white-space:nowrap}td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.wrap{overflow:auto}summary{cursor:pointer;color:#143c57;padding:10px 0;font-weight:600}
details{border-top:1px solid #dde5e8;padding:4px 0}details[open]>summary{color:#007361}
em{display:inline-block;font-size:13px;font-style:normal;line-height:1.4;padding:3px 9px;border-radius:6px;background:#e4f4ef;color:#116a59;margin:0 4px}
.muted,small{font-size:14px;color:#516779;font-weight:400}small{display:block;overflow-wrap:anywhere}
article{border-left:3px solid #d5e0e6;margin:10px 0 18px;padding:8px 14px;overflow-wrap:anywhere}
article:target{background:#fffaeb;border-color:#c38805}.refs{padding-left:1.4em}.refs li{padding:5px 0}article a{font-size:13px}[hidden]{display:none}
blockquote{margin:5px 0 9px}mark{background:#ffe5a7;border-radius:3px;padding:1px;color:#312600}
label{display:flex;gap:10px;align-items:flex-start;margin:11px 0}input[type=checkbox]{accent-color:#147364;min-width:17px;height:17px}
input:checked+span{color:#637585;text-decoration:line-through}select,input[type=search]{max-width:100%;border:1px solid #b9c9d2;background:white;border-radius:7px;padding:9px;color:#153957;font:inherit}
.controls{display:flex;gap:10px;flex-wrap:wrap;margin:15px 0}.controls input{flex:1;min-width:140px}
.notice{background:#fff5da;border-left:4px solid #d4961b;padding:12px 16px}
strong{color:#075e56}a{color:#00685b}p{overflow-wrap:anywhere} .ai{white-space:pre-wrap}
@media(max-width:850px){.grid{grid-template-columns:1fr}section,header{padding:16px}header{grid-template-columns:1fr}.score{display:flex;align-items:center;gap:8px}.score b{font-size:26px}}
@media print{body{background:white;font-size:10pt}main{width:100%;margin:0}section,header{padding:12px}header,.score b,header a,.over{background:white;color:#193044}.controls{display:none}.grid{display:block}tr,article{break-inside:avoid} .wrap{overflow:visible}}
"""
SCRIPT = """
const choices=['lot','scope','query'].map(id=>document.getElementById(id));
function apply(){
 const [lot,scope,term]=choices.map(el=>el.value.trim().toLowerCase());
 let total=0;
 for(const group of document.querySelectorAll('details.rule')){
  let count=0;
  for(const entry of group.querySelectorAll('article')){
   const lots=entry.dataset.lots;
   entry.hidden=!!((lot && lots && !lots.split(',').includes(lot)) ||
     (scope && entry.dataset.scope.toLowerCase()!==scope) || (term && !entry.textContent.toLowerCase().includes(term)));
   if(!entry.hidden)count++;
  }
  group.querySelector('.count').textContent=count;
  const badge=group.querySelector('summary em');
  if(badge)badge.hidden=!!(lot||scope||term);
  group.hidden=!count && !!(lot||scope||term);
  group.open=!!term && count>0;
  total+=count;
 }
 document.getElementById('hits').textContent='Показано выдержек: '+total;
}
choices.forEach(el=>el.addEventListener('input',apply));
function jump(){
 const target=document.getElementById(location.hash.slice(1));
 if(!target||target.tagName!=='ARTICLE')return;
 choices.forEach(el=>el.value='');
 apply();
 target.closest('details').open=true;
 target.scrollIntoView({block:'center'});
}
window.addEventListener('hashchange',jump);
jump();
"""


def lot_table(items: list[Position]) -> str:
    rows = []
    for p in items:
        qty = (
            f"{p.quantity:,.6f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")
            if p.quantity is not None
            else "—"
        )
        rows.append(
            f"<tr><td>{h(p.lot or '—')}</td><td>{h(p.name)}<small>{h(p.source)} · {h(p.location)}</small></td>"
            f"<td>{h(p.okrb or '—')}</td><td class=num>{qty}</td><td>{h(p.unit or '—')}</td></tr>"
        )
    return (
        "<div class=wrap><table><thead><tr><th>Лот</th><th>Наименование и источник</th><th>ОКРБ</th>"
        "<th>Количество</th><th>Ед.</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def quote(i: int, f: Evidence) -> str:
    start = f.quote.find(f.trigger)
    end = start + len(f.trigger)
    excerpt = (
        h(f.quote[:start]) + "<mark>" + h(f.trigger) + "</mark>" + h(f.quote[end:])
        if start >= 0
        else h(f.quote)
    )
    lots = ",".join(f.lots)
    scope = h(f.scope)
    value = f.value or ("Есть указание об отсутствии" if f.negated else "")
    return (
        f'<article id="e{i}" data-lots="{h(lots)}" data-scope="{scope}"><small>[{i}] · {scope}'
        f" · {h('Лоты ' + lots if lots else 'Общее условие')} {' · OCR' if f.ocr else ''}</small>"
        f"<strong>{h(value)}</strong><blockquote>{excerpt}</blockquote>"
        f'<small>{h(f.source)} · {h(f.location)}</small><a href="#review">Вернуться к проверке ↑</a></article>'
    )


def render(report: Report) -> str:
    def options(values: list[str]) -> str:
        return "".join(f"<option>{h(v)}</option>" for v in values)

    groups: dict[str, list[tuple[int, Evidence]]] = defaultdict(list)
    for i, f in enumerate(report.findings, 1):
        groups[f.kind].append((i, f))
    refs = []
    for kind in (
        "delay",
        "bid",
        "performance",
        "fee",
        "preference",
        "registry",
        "registration",
        "special",
    ):
        entries = [
            (i, f)
            for i, f in groups[kind]
            if not f.ocr and f.scope not in ("Пример заполнения", "Услуга организатора")
        ]
        if not entries:
            continue
        if kind == "registration":
            entries.sort(
                key=lambda pair: (
                    not re.search(r"копи[яиюй]|предостав\w*|представ\w*", pair[1].quote, re.I)
                )
            )
        if kind == "special":
            entries.sort(
                key=lambda pair: (
                    not pair[1].lots or not re.search("перестерилиз|замен", pair[1].trigger, re.I)
                )
            )
        i, f = entries[0]
        hint = f.value or ("не требуется" if f.negated else f.location)
        if kind == "special" and f.lots:
            hint = "лоты " + ", ".join(f.lots)
        refs.append(f'<li><a href="#e{i}">{h(LABELS[kind])} · {h(hint)}</a></li>')
    links = (
        '<h2>Проверить по документам</h2><ul class="refs">' + "".join(refs) + "</ul>"
        if refs
        else ""
    )
    sections = []
    for kind, label in LABELS.items():
        group = groups[kind]
        tag = ""
        if group:
            f = group[0][1]
            hint = f.value or ("Указано отсутствие" if f.negated else "")
            if (
                hint
                and len(hint) < 60
                and not f.ocr
                and f.scope not in ("Пример заполнения", "Услуга организатора")
            ):
                tag = f"<em>{h(hint)} · сверить контекст</em>"
        sections.append(
            f'<details class="rule"><summary>{h(label)} {tag} <span class="muted"> · '
            f'<span class="count">{len(group)}</span></span></summary>'
            + (
                "".join(quote(i, f) for i, f in group)
                or "Совпадений нет. Уточните требование вручную."
            )
            + "</details>"
        )
    factors = "".join(
        f"<tr><td>{h(f.name)}</td><td class=num><strong>{f.points:+d}</strong></td><td>{h(f.reason)}</td></tr>"
        for f in report.factors
    )
    tasks = "".join(
        f"<label><input type=checkbox><span>{h(s)}</span></label>" for s in report.actions
    )
    warnings = "".join(f"<p>{h(w)}</p>" for w in report.warnings)
    if warnings:
        warnings = f'<div class="notice">{warnings}</div>'
    ai = (
        '<section><h2>Пояснение ИИ · требует проверки</h2><p class="ai">'
        + re.sub(r"\[(\d+)\]", r'<a href="#e\1">[\1]</a>', h(report.ai_note))
        + "</p></section>"
        if report.ai_note
        else ""
    )
    docs = "".join(
        f"<tr><td>{h(c.name)}</td><td>{c.chars}</td><td>{c.ocr_pages}</td><td>{h(' · '.join(c.issues) or '—')}</td></tr>"
        for c in report.coverage
    )
    positions = [i for i in report.positions if not i.component]
    components = [i for i in report.positions if i.component]
    lots = sorted(
        {p.lot for p in report.positions if p.lot}
        | {lot for f in report.findings for lot in f.lots},
        key=lambda v: int(v) if v.isdecimal() else 0,
    )
    scope = options(sorted({f.scope for f in report.findings}))
    url = (
        f'<a href="{h(report.url)}" rel="noreferrer">Карточка на портале ↗</a>'
        if report.url.startswith("https://")
        else ""
    )
    deadline = (
        datetime.fromisoformat(report.deadline)
        .astimezone(MINSK)
        .strftime("%d.%m.%Y %H:%M:%S · Минск")
        if report.deadline
        else "уточнить"
    )
    budget = short_money(report.budget_byn) if report.budget_byn is not None else "не указан"
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
    <title>Анализ ТЗ · {h(report.number)}</title><style>{STYLE}</style></head>
    <body><main><header><div><div class="over">АНАЛИЗ ТЗ &nbsp; / &nbsp; {h(report.number)}</div>
    <h1>{h(report.title)}</h1><p>Бюджет · {budget}</p><p>Подать до · {deadline}</p>{url}</div>
    <div class="score">ПРИОРИТЕТ<b>{report.score}</b>из 100</div></header>
    <section><h2>Рекомендация продавцу</h2><p>{h(report.recommendation)}</p>{warnings}</section>{ai}
    <div class="grid" id="review"><section><h2>Что проверить перед подачей</h2>{tasks or "Нет подтверждённых условий. Проверьте документы."}
    <small>Отметки действуют до закрытия страницы.</small></section>
    <section><h2>Расчёт оценки</h2><table><tbody>{factors}</tbody></table>
    <p class="muted">Баллы отражают приоритет проверки. Для оплаты взят наибольший срок из основных условий. Вероятность победы и маржа не рассчитаны.</p>{links}</section></div>
    <section><h2>Позиции · {len(positions)}</h2>{lot_table(positions)}
    <details><summary>Комплектация · {len(components)} строк для сверки</summary><p>Вложенные позиции не суммируются с комплектами. Сверьте распознанные строки с оригиналом.</p>{lot_table(components)}</details></section>
    <section><h2>Условия и первоисточники</h2>
    <p>Откройте раздел, чтобы увидеть цитаты. Фильтр лота сохраняет общие условия. Числа рядом с заголовками показывают количество совпадений, включая повторения в разных договорах.</p>
    <div class="controls"><select id="lot" aria-label="Лот"><option value="">Все лоты</option>{options(lots)}</select>
    <select id="scope" aria-label="Контекст"><option value="">Все контексты</option>{scope}</select>
    <input id="query" type="search" aria-label="Поиск по тексту" placeholder="Поиск по выдержкам или именам файлов"></div>
    <p id="hits" class="muted">Показано выдержек: {len(report.findings)}</p>{"".join(sections)}</section>
    <section><details><summary>Документы · {len(report.coverage)} файлов</summary><div class="wrap"><table>
    <thead><tr><th>Источник</th><th>Знаков</th><th>Страниц OCR</th><th>Замечания</th></tr></thead><tbody>{docs}</tbody></table></div>
    </details></section></main><script>{SCRIPT}</script></body></html>"""


def export(report: Report, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in (
        ("ANALYSIS.html", render(report)),
        ("ANALYSIS.json", report.model_dump_json(indent=2)),
    ):
        target = directory / name
        payload = content.encode("utf-8")
        if (
            target.is_file()
            and target.stat().st_size == len(payload)
            and target.read_bytes() == payload
        ):
            continue
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
            tmp = Path(out.name)
            out.write(payload)
        try:
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
