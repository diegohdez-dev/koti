"""Command line entry point.

Examples:
    python -m app.cli extract data/quotes/quote_01_metales_vertice.pdf
    python -m app.cli extract data/quotes            # every PDF in the folder
    python -m app.cli extract data/quotes --json     # also print the full JSON
    python -m app.cli list                           # extractions stored in PostgreSQL
    python -m app.cli scan data/quotes               # look for prompt injection, without AI
    python -m app.cli costs                          # cost per operation, quote and comparison
    python -m app.cli sync                           # bring the purchase history from Odoo
    python -m app.cli ask "¿Qué tan cumplido es Insumos Brújula?"
    python -m app.cli vendors                        # exact reliability numbers per vendor
    python -m app.cli context                        # vendor history for each extracted quote
    python -m app.cli compare SC-2026-014            # agent: compare, recommend, draft RFQ in Odoo
    python -m app.cli compare SC-2026-014 --no-draft # recommend only, write nothing to Odoo
    python -m app.cli eval extraction                # stage 4: extraction accuracy per field
    python -m app.cli eval recommendation --runs 3   # stage 4: does the agent choose like a person?
    python -m app.cli eval report                    # write the report from the saved results
"""

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import select

from app.config import get_settings
from app.db import LlmCall, QuoteExtraction, SessionLocal, save_llm_call, find_by_sha256, init_db, recent_extractions, save_extraction
from app.agent import run_comparison
from app.extraction import extract_quote
from app.history import sync_history
from app.llm import LLMError, backup_chain, get_llm_client
from app.llm.usage import set_recorder, usage_scope
from app.odoo_client import OdooClient, OdooError
from app.pdf_reader import EmptyPdfTextError
from app.products import sync_products
from app.rag import ask
from app.comparison import comparison_text
from app.injection import scan_pdf
from app import evals
from app.vendors import describe_stats, find_vendor, normalize_name, vendor_stats


def collect_pdfs(paths: list[str]) -> list[Path]:
    pdfs = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            pdfs += sorted(path.glob("*.pdf"))
        elif path.suffix.lower() == ".pdf" and path.is_file():
            pdfs.append(path)
        else:
            print(f"Omitido (no es un PDF ni una carpeta): {path}")
    return pdfs


def cmd_extract(args: argparse.Namespace) -> int:
    pdfs = collect_pdfs(args.paths)
    if not pdfs:
        print("No hay PDF para procesar.")
        return 1

    init_db()
    llm = get_llm_client(get_settings())
    failures = 0

    for pdf in pdfs:
        pdf_bytes = pdf.read_bytes()
        sha256 = hashlib.sha256(pdf_bytes).hexdigest()
        print(f"\n== {pdf.name}")

        with SessionLocal() as session:
            existing = find_by_sha256(session, sha256)
        if existing and not args.force:
            print(f"   Ya extraída (#{existing.id}); usa --force para extraerla de nuevo.")
            continue

        try:
            with usage_scope("extraccion", pdf.name):
                result = extract_quote(pdf_bytes, llm, few_shot=get_settings().extraction_few_shot)
        except (EmptyPdfTextError, LLMError) as exc:
            print(f"   ERROR: {exc}")
            failures += 1
            continue
        except ValidationError as exc:
            print(f"   ERROR: el LLM devolvió datos que no cumplen el esquema:\n{exc}")
            failures += 1
            continue

        quote = result.quote
        total = f"{quote.total:,.2f}" if quote.total is not None else "?"
        cost = f"{result.cost_usd:.6f} USD" if result.cost_usd is not None else "precio desconocido"
        print(f"   {quote.vendor_name} | total {total} {quote.currency or '(moneda no especificada)'}"
              f" | {len(quote.items)} ítems | entrega {quote.lead_time_days or '?'} días")
        print(f"   Tokens: entrada {result.llm.input_tokens}, salida {result.llm.output_tokens}"
              f" (pensamiento {result.llm.thinking_tokens}) | costo teórico {cost}")
        for warning in quote.warnings:
            print(f"   Advertencia: {warning}")
        for problem in result.checks:
            print(f"   Las cuentas no cuadran: {problem}")
        for finding in result.security_findings:
            print(f"   ¡POSIBLE INYECCIÓN DE PROMPTS! {finding}")
        if args.json:
            print(json.dumps(quote.model_dump(mode="json"), ensure_ascii=False, indent=2))

        if args.no_save:
            continue
        with SessionLocal() as session:
            row = save_extraction(session, pdf.name, sha256, result)
        print(f"   Guardada como #{row.id}")

    print(f"\nProcesados: {len(pdfs)} | con error: {failures}")
    return 1 if failures else 0


def cmd_scan(args: argparse.Namespace) -> int:
    """Look for prompt injection in PDFs, by code and without AI; update saved extractions."""
    pdfs = collect_pdfs(args.paths)
    init_db()
    found = 0
    for pdf in pdfs:
        pdf_bytes = pdf.read_bytes()
        findings = scan_pdf(pdf_bytes)
        found += bool(findings)
        print(f"{pdf.name}: " + ("limpio" if not findings else "¡POSIBLE INYECCIÓN DE PROMPTS!"))
        for finding in findings:
            print(f"   {finding}")
        with SessionLocal() as session:  # every saved extraction of this exact file
            sha256 = hashlib.sha256(pdf_bytes).hexdigest()
            # Same bytes, or same name and never scanned (extracted from an older version of the file).
            rows = session.scalars(select(QuoteExtraction).where(
                (QuoteExtraction.file_sha256 == sha256)
                | ((QuoteExtraction.file_name == pdf.name) & QuoteExtraction.security_findings.is_(None))
            )).all()
            for row in rows:
                row.security_findings = findings
            session.commit()
    print(f"\nRevisados: {len(pdfs)} | con señales de inyección: {found}")
    return 0


def cmd_costs(args: argparse.Namespace) -> int:
    """Stage 4: what each kind of work costs, from every AI call recorded in llm_calls."""
    init_db()
    with SessionLocal() as session:
        calls = session.scalars(select(LlmCall).order_by(LlmCall.id)).all()
    if not calls:
        print("Todavía no hay llamadas registradas. Se registran desde la etapa 4.")
        return 0

    def money(v):
        return f"{v:.6f}"

    groups: dict[str, list] = {}
    for c in calls:
        groups.setdefault(c.operation, []).append(c)
    print("Costo teórico con precios del plan de pago (en el plan gratuito no se cobra).\n")
    print(f"{'Operación':22} {'Corridas':>8} {'Llamadas':>8} {'Tokens ent.':>12} {'Tokens sal.':>12}"
          f" {'Costo USD':>11} {'Por corrida':>12}")
    for operation, rows in groups.items():
        runs = len({c.scope_id for c in rows})
        cost = sum((c.cost_usd or 0) for c in rows)
        print(f"{operation:22} {runs:>8} {len(rows):>8} {sum(c.input_tokens for c in rows):>12,}"
              f" {sum(c.output_tokens for c in rows):>12,} {money(cost):>11} {money(cost / runs):>12}")
    unpriced = sorted({c.model for c in calls if c.cost_usd is None})
    if unpriced:
        print(f"\nSin precio conocido (no suman al costo): {', '.join(unpriced)}")

    print("\nPor cotización y por solicitud:")
    refs: dict[tuple[str, str], list] = {}
    for c in calls:
        if c.reference:
            refs.setdefault((c.operation, c.reference), []).append(c)
    for (operation, reference), rows in sorted(refs.items(), key=lambda kv: kv[0][1]):
        runs = len({c.scope_id for c in rows})
        cost = sum((c.cost_usd or 0) for c in rows)
        kinds = ", ".join(f"{k} ×{n}" for k, n in sorted(
            {k: sum(1 for c in rows if c.kind == k) for k in {c.kind for c in rows}}.items()))
        print(f"  {reference:42} {operation:18} {runs} corrida(s)  {money(cost)} USD  ({kinds})")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    init_db()
    with SessionLocal() as session:
        rows = recent_extractions(session, args.limit)
    if not rows:
        print("Todavía no hay cotizaciones extraídas.")
        return 0
    print(f"{'#':>4}  {'Proveedor':28} {'Total':>12} {'Mon.':4} {'Tokens':>11} {'Costo USD':>10}  Archivo")
    for r in rows:
        total = f"{r.total:,.2f}" if r.total is not None else "?"
        cost = f"{r.cost_usd:.6f}" if r.cost_usd is not None else "?"
        print(f"{r.id:>4}  {r.vendor_name[:28]:28} {total:>12} {r.currency or '?':4}"
              f" {r.input_tokens:>5}/{r.output_tokens:<5} {cost:>10}  {r.file_name}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    init_db()
    settings = get_settings()
    try:
        odoo, llm = OdooClient.from_settings(settings), get_llm_client(settings)
        with usage_scope("sync"):
            report = sync_history(odoo, llm, full=args.full, reembed=args.reembed)
            products = sync_products(odoo, llm)
    except (OdooError, LLMError) as exc:
        print(f"ERROR: {exc}")
        return 1
    print(f"Órdenes leídas de Odoo: {report.fetched} (nuevas {report.created}, actualizadas {report.updated})")
    print(f"Embeddings generados: {report.embedded}")
    print(f"Productos comprables en Odoo: {products.fetched} (embeddings generados: {products.embedded})")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    """Stage 3: compare the quotes of a purchase request and draft the order in Odoo."""
    init_db()
    settings = get_settings()
    chain = backup_chain(settings)
    backup = f" (respaldo: {chain})" if chain else ""
    print(f"Comparando las cotizaciones de {args.request} con {settings.llm_model}{backup}...")
    try:
        with usage_scope("comparacion", args.request.upper()):
            result = run_comparison(get_llm_client(settings), OdooClient.from_settings(settings), args.request,
                                    create_drafts=not args.no_draft)
    except (OdooError, LLMError) as exc:
        print(f"ERROR: {exc}")
        return 1

    if args.show_comparison:
        print("\n--- Comparación calculada con código ---")
        print(comparison_text(result.comparison))

    print("\n--- Lo que hizo el agente ---")
    for entry in result.tool_log:
        args_text = ", ".join(f"{k}={v!r}" for k, v in entry["args"].items()) if entry["tool"] != "submit_recommendation" else "..."
        print(f"  ronda {entry['round']}: {entry['tool']}({args_text})")
        print(f"      -> {entry['result'][:160]}")

    if result.error:
        print(f"\nERROR: {result.error}")
    rec = result.recommendation
    if rec:
        print("\n--- Recomendación ---")
        if rec.recommended_quote_id:
            print(f"Proveedor: {rec.recommended_vendor} (cotización #{rec.recommended_quote_id}), confianza {rec.confidence}")
        else:
            print(f"Ninguna cotización recomendada (confianza {rec.confidence})")
        print(f"\n{rec.summary}\n")
        print("Razones:")
        for reason in rec.reasons:
            print(f"  + {reason}")
        print("Riesgos:")
        for risk in rec.risks or ["ninguno"]:
            print(f"  ! {risk}")
        print("Alternativas descartadas:")
        for alt in rec.alternatives:
            print(f"  - #{alt.quote_id} {alt.vendor_name}: {alt.why_not}")

    print("\n--- Odoo ---")
    if result.draft:
        d = result.draft
        if d.created:
            print(f"Creado: {d.name} para {d.vendor_name}, solicitud de cotización en BORRADOR, "
                  f"{d.amount_untaxed:,.2f} sin impuestos / {d.amount_total:,.2f} con impuestos {d.currency}. "
                  "Revísala y confírmala en Odoo.")
            for check in d.checks:
                print(f"  ! {check}")
        else:
            print(f"Esta solicitud ya tiene la orden {d.name} ({d.vendor_name}); no se creó otra.")
            if rec and rec.recommended_vendor and normalize_name(rec.recommended_vendor) != normalize_name(d.vendor_name):
                print(f"ATENCIÓN: ahora el agente recomienda a {rec.recommended_vendor}. "
                      f"Si prefieres esta opción, cancela {d.name} en Odoo y vuelve a correr la comparación.")
    elif result.blockers:
        print("No se creó borrador: " + "; ".join(result.blockers))
    elif args.no_draft:
        print("No se creó borrador (--no-draft).")
    cost = f"{result.cost_usd:.6f} USD" if result.cost_usd is not None else "precio desconocido"
    print(f"\nTokens: entrada {result.input_tokens}, salida {result.output_tokens} | costo teórico {cost}"
          f" | modelos: {', '.join(result.models)} | corrida #{result.run_id}")
    return 0 if not result.error else 1


def cmd_ask(args: argparse.Namespace) -> int:
    init_db()
    try:
        with usage_scope("pregunta"):
            result = ask(args.question, get_llm_client(get_settings()), k=args.k)
    except LLMError as exc:
        print(f"ERROR: {exc}")
        return 1

    print(f"\n{result.answer.answer}\n")
    if not result.answer.enough_data:
        print("(El modelo indica que no hay datos suficientes para responder.)")
    if result.answer.cited_orders:
        print(f"Órdenes citadas: {', '.join(result.answer.cited_orders)}")
    if result.invented_citations:
        print(f"ATENCIÓN: citó órdenes que no estaban en el contexto: {', '.join(result.invented_citations)}")
    if args.show_context:
        print("\nDatos exactos (SQL):")
        for fact in result.vendor_facts:
            print(f"  - {fact}")
        print("\nÓrdenes recuperadas (distancia coseno, menor = más parecida):")
        for r in result.retrieved:
            print(f"  {r.distance:.3f}  {r.name}  {r.vendor_name}")
    cost = f"{result.cost_usd:.6f} USD" if result.cost_usd is not None else "precio desconocido"
    print(f"\nTokens: entrada {result.llm.input_tokens}, salida {result.llm.output_tokens} | costo teórico {cost}")
    return 0


def cmd_vendors(args: argparse.Namespace) -> int:
    init_db()
    with SessionLocal() as session:
        stats = vendor_stats(session)
    if not stats:
        print("No hay historial. Corre primero: python -m app.cli sync")
        return 1
    for s in stats:
        print(f"- {describe_stats(s)}")
    return 0


def cmd_context(args: argparse.Namespace) -> int:
    """For each extracted quote, show what the purchase history says about its vendor."""
    init_db()
    with SessionLocal() as session:
        if args.ids:
            quotes = [q for q in (session.get(QuoteExtraction, i) for i in args.ids) if q]
        else:  # latest extraction of each file
            latest = {}
            for q in recent_extractions(session, limit=500):
                latest.setdefault(q.file_name, q)
            quotes = sorted(latest.values(), key=lambda q: q.file_name)

        for q in quotes:
            total = f"{q.total:,.2f} {q.currency or '?'}" if q.total is not None else "?"
            print(f"\n#{q.id} {q.file_name}: {q.vendor_name}, total {total}")
            match = find_vendor(session, q.vendor_name)
            if match is None:
                print("   Sin historial en Odoo: proveedor nuevo o con otro nombre.")
                continue
            if match.score < 1:
                print(f"   Coincide con '{match.vendor_name}' en Odoo (similitud {match.score:.2f})")
            [stats] = vendor_stats(session, match.vendor_odoo_id) or [None]
            print(f"   {describe_stats(stats)}" if stats else "   Está en Odoo pero sin órdenes confirmadas.")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    """Stage 4: measure the system against the answers a person wrote."""
    if args.suite == "report":
        results = evals.load_results(tag=args.tag)
        report = evals.build_report(results, args.tag)
        path = evals.EVALS_DIR / "results" / f"report-{args.tag}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(report, encoding="utf-8")
        print(report)
        print(f"Guardado en {path}")
        return 0

    init_db()
    if args.saved:
        if args.suite != "extraction":
            print("--saved solo aplica a la extracción.")
            return 1
        run = evals.run_saved_extraction_eval(args.tag)
        print(f"\nResultados nuevos: {run.recorded}. Para ver el reporte: python -m app.cli eval report --tag {args.tag}")
        return 0
    settings = get_settings()
    llm = get_llm_client(settings)
    print(f"Eval de {args.suite} ({args.tag}) con {settings.llm_model}. Lo ya medido no se repite.")
    if args.suite == "extraction":
        run = evals.run_extraction_eval(llm, args.tag, runs=args.runs or 1, only=args.only,
                                        few_shot=args.few_shot)
    else:
        try:
            odoo = OdooClient.from_settings(settings)
        except OdooError as exc:
            print(f"ERROR: {exc}")
            return 1
        run = evals.run_recommendation_eval(llm, odoo, args.tag, runs=args.runs or 3, only=args.only)

    print(f"\nResultados nuevos: {run.recorded}.")
    if run.skipped_errors:
        print(f"{len(run.skipped_errors)} fallaron por la IA y se reintentan la próxima vez.")
    if run.stopped_by_quota:
        print("Se acabó la cuota de la IA. Corre el mismo comando más tarde: retoma donde quedó.")
        return 1
    print("Para ver el reporte: python -m app.cli eval report" + (f" --tag {args.tag}" if args.tag != "base" else ""))
    return 1 if run.skipped_errors else 0


def cmd_serve(args: argparse.Namespace) -> int:
    """Stage 6: the HTTP API that receives Odoo's notices."""
    import uvicorn

    settings = get_settings()
    if not settings.koti_webhook_secret:
        print("Falta KOTI_WEBHOOK_SECRET en .env (corre: python -m app.cli connect-odoo).")
        return 1
    init_db()
    uvicorn.run("app.api:app", host=settings.koti_host, port=settings.koti_port)
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    """Stage 6: process the jobs Odoo asked for."""
    from app.worker import run_worker

    print("Koti: trabajador en marcha" + (" (hasta vaciar la cola)" if args.once else " (Ctrl+C para parar)"), flush=True)
    try:
        processed = run_worker(once=args.once)
    except KeyboardInterrupt:
        return 0
    print(f"Trabajos procesados: {processed}")
    return 0


def cmd_jobs(args: argparse.Namespace) -> int:
    from app.db import Job

    init_db()
    with SessionLocal() as session:
        rows = session.scalars(select(Job).order_by(Job.id.desc()).limit(args.limit)).all()
    for job in rows:
        target = {"extract": f"adjunto {job.payload.get('attachment_id')}", "compare": f"grupo {job.payload.get('group_id')}",
                  "sync": "historial"}.get(job.kind, "")
        detail = job.error if job.status != "done" else json.dumps(job.result, ensure_ascii=False)
        print(f"#{job.id:<4} {job.kind:<8} {target:<14} {job.status:<8} intentos {job.attempts} | {(detail or '')[:110]}")
    return 0


def cmd_connect_odoo(args: argparse.Namespace) -> int:
    """Stage 6: install or update koti_purchase in Odoo and give it the address and the secret."""
    from app.companies import get_company
    from app.odoo_setup import connect_odoo
    from app.tenant import current_company_id

    try:
        for line in connect_odoo(get_settings(), get_company(company_id=current_company_id()).slug):
            print(line)
    except OdooError as exc:
        print(f"ERROR: {exc}")
        return 1
    return 0


def cmd_company(args: argparse.Namespace) -> int:
    """Stage 5: register and look at companies (an administrator's job, not a company's)."""
    import getpass
    import secrets as pysecrets

    from app import companies
    from app.crypto import ensure_master_key

    if ensure_master_key():
        print("Llave maestra nueva guardada en .env (KOTI_MASTER_KEY). Respáldala: sin ella no se leen las claves.")
    init_db()
    env = companies.env_settings()

    if args.action == "init":
        # The first company is the one .env already describes; its old rows become its rows.
        company = companies.create_company(
            slug=args.slug or "empresa-a", name=args.name or "Empresa A (demo)", odoo_url=env.odoo_url,
            odoo_db=env.odoo_db, odoo_api_key=env.odoo_api_key,
            webhook_secret=env.koti_webhook_secret or pysecrets.token_urlsafe(32),
            llm_provider=env.llm_provider, llm_model=env.llm_model, llm_fallback_model=env.llm_fallback_model,
            llm_backup_provider=env.llm_backup_provider, llm_backup_model=env.llm_backup_model,
            gemini_api_key=env.gemini_api_key, groq_api_key=env.groq_api_key,
        )
        init_db()  # assigns the rows from before stage 5 to this company
        print(f"Empresa {company.slug} (#{company.id}) creada con la configuración de .env; los datos existentes son suyos.")
    elif args.action == "add":
        if not (args.slug and args.name and args.odoo_db and args.llm_provider and args.llm_model):
            print("Faltan datos: --slug, --name, --odoo-db, --llm-provider y --llm-model son obligatorios.")
            return 1
        api_key = None if args.odoo_key_later else getpass.getpass(
            "API key de Odoo del usuario Koti (no se muestra; Enter para darla después): ")
        company = companies.create_company(
            slug=args.slug, name=args.name, odoo_url=args.odoo_url or env.odoo_url, odoo_db=args.odoo_db,
            odoo_api_key=api_key or None, webhook_secret=pysecrets.token_urlsafe(32),
            llm_provider=args.llm_provider, llm_model=args.llm_model, llm_fallback_model=args.llm_fallback_model,
            llm_backup_provider=args.llm_backup_provider, llm_backup_model=args.llm_backup_model,
            # In this demo the AI keys are the ones in .env; a real company would bring its own.
            gemini_api_key=env.gemini_api_key if args.ai_keys_from_env else None,
            groq_api_key=env.groq_api_key if args.ai_keys_from_env else None,
        )
        print(f"Empresa {company.slug} (#{company.id}) creada. Secretos guardados cifrados.")
        if not api_key:
            print(f"Cuando tengas la API key: python -m app.cli company set-odoo-key --slug {company.slug}")
    elif args.action == "set-odoo-key":
        api_key = getpass.getpass(f"API key de Odoo para {args.slug} (no se muestra): ")
        if not api_key:
            print("No se cambió nada.")
            return 1
        companies.set_odoo_api_key(args.slug, api_key)
        print(f"API key de {args.slug} guardada cifrada.")
    else:  # list
        from app.db import admin_engine
        with admin_engine.connect() as conn:  # across companies on purpose: the administrator's view
            stats = {row[0]: row[1:] for row in conn.exec_driver_sql("""
                SELECT c.id,
                       (SELECT count(*) FROM quote_extractions q WHERE q.company_id = c.id),
                       (SELECT count(*) FROM llm_calls l WHERE l.company_id = c.id),
                       (SELECT coalesce(sum(cost_usd), 0) FROM llm_calls l WHERE l.company_id = c.id)
                FROM companies c""")}
        for c in companies.list_companies():
            quotes, calls, cost = stats.get(c.id, (0, 0, 0))
            keys = ", ".join(k for k, v in [("Odoo", c.odoo_api_key_enc), ("Gemini", c.gemini_api_key_enc),
                                            ("Groq", c.groq_api_key_enc)] if v) or "ninguna"
            print(f"#{c.id} {c.slug:<12} {c.name:<22} Odoo {c.odoo_db:<18} IA {c.llm_provider}/{c.llm_model}"
                  f" | claves: {keys} | {quotes} cotizaciones, {calls} llamadas a la IA, {float(cost):.6f} USD")
    return 0


# Commands that serve every company, or manage them: they choose the company themselves.
MULTI_COMPANY = {"company", "serve", "worker"}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # accents in the Windows console
    sys.stderr.reconfigure(encoding="utf-8")
    # Show retries and model switches (app/llm/resilience.py) while a command runs.
    logging.basicConfig(level=logging.WARNING, format="  [IA] %(message)s")
    set_recorder(save_llm_call)  # every AI call is stored in llm_calls (see the costs command)

    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Koti: comparador de cotizaciones")
    parser.add_argument("--company", help="Empresa (slug) con la que se trabaja; por defecto KOTI_COMPANY de .env")
    sub = parser.add_subparsers(dest="command", required=True)

    company = sub.add_parser("company", help="Empresas: init, add, set-odoo-key, list (etapa 5)")
    company.add_argument("action", choices=["init", "add", "set-odoo-key", "list"])
    company.add_argument("--slug")
    company.add_argument("--name")
    company.add_argument("--odoo-url", help="Por defecto el de .env")
    company.add_argument("--odoo-db")
    company.add_argument("--llm-provider", choices=["gemini", "groq"])
    company.add_argument("--llm-model")
    company.add_argument("--llm-fallback-model")
    company.add_argument("--llm-backup-provider", choices=["gemini", "groq"])
    company.add_argument("--llm-backup-model")
    company.add_argument("--ai-keys-from-env", action="store_true", help="Usar las claves de IA de .env (demo)")
    company.add_argument("--odoo-key-later", action="store_true", help="No pedir ahora la API key de Odoo")
    company.set_defaults(func=cmd_company)

    extract = sub.add_parser("extract", help="Extraer cotizaciones PDF y guardarlas en PostgreSQL")
    extract.add_argument("paths", nargs="+", help="Archivos PDF o carpetas con PDF")
    extract.add_argument("--json", action="store_true", help="Imprimir el JSON completo")
    extract.add_argument("--no-save", action="store_true", help="No guardar en la base de datos")
    extract.add_argument("--force", action="store_true", help="Extraer aunque el PDF ya esté guardado")
    extract.set_defaults(func=cmd_extract)

    costs = sub.add_parser("costs", help="Costo por operación, por cotización y por comparación")
    costs.set_defaults(func=cmd_costs)

    scan = sub.add_parser("scan", help="Buscar inyección de prompts en PDF, sin IA")
    scan.add_argument("paths", nargs="+", help="Archivos PDF o carpetas")
    scan.set_defaults(func=cmd_scan)

    listing = sub.add_parser("list", help="Ver las cotizaciones guardadas")
    listing.add_argument("--limit", type=int, default=50)
    listing.set_defaults(func=cmd_list)

    sync = sub.add_parser("sync", help="Traer el historial de compras de Odoo y generar embeddings")
    sync.add_argument("--full", action="store_true", help="Traer todas las órdenes, no solo las que cambiaron")
    sync.add_argument("--reembed", action="store_true", help="Regenerar todos los embeddings")
    sync.set_defaults(func=cmd_sync)

    question = sub.add_parser("ask", help="Preguntar sobre los proveedores (RAG sobre el historial)")
    question.add_argument("question", help="La pregunta, entre comillas")
    question.add_argument("-k", type=int, default=6, help="Cuántas órdenes recuperar (por defecto 6)")
    question.add_argument("--show-context", action="store_true", help="Mostrar qué contexto recibió el modelo")
    question.set_defaults(func=cmd_ask)

    vendors = sub.add_parser("vendors", help="Números exactos de cumplimiento por proveedor")
    vendors.set_defaults(func=cmd_vendors)

    context = sub.add_parser("context", help="Historial del proveedor de cada cotización extraída")
    context.add_argument("ids", nargs="*", type=int, help="Números de extracción (por defecto, todas)")
    context.set_defaults(func=cmd_context)

    compare = sub.add_parser("compare", help="Comparar las cotizaciones de una solicitud y crear el borrador en Odoo")
    compare.add_argument("request", help="Referencia de la solicitud, por ejemplo SC-2026-014")
    compare.add_argument("--no-draft", action="store_true", help="Solo recomendar, sin escribir en Odoo")
    compare.add_argument("--show-comparison", action="store_true", help="Mostrar la tabla que recibe el agente")
    compare.set_defaults(func=cmd_compare)

    serve = sub.add_parser("serve", help="API HTTP que recibe los avisos de Odoo (etapa 6)")
    serve.set_defaults(func=cmd_serve)

    worker = sub.add_parser("worker", help="Procesar los trabajos que pidió Odoo (etapa 6)")
    worker.add_argument("--once", action="store_true", help="Vaciar la cola y terminar")
    worker.set_defaults(func=cmd_worker)

    job_list = sub.add_parser("jobs", help="Ver los últimos trabajos de la cola")
    job_list.add_argument("--limit", type=int, default=20)
    job_list.set_defaults(func=cmd_jobs)

    connect = sub.add_parser("connect-odoo", help="Instalar koti_purchase en Odoo y darle la dirección y el secreto")
    connect.set_defaults(func=cmd_connect_odoo)

    evaluation = sub.add_parser("eval", help="Medir el sistema contra las respuestas correctas (etapa 4)")
    evaluation.add_argument("suite", choices=["extraction", "recommendation", "report"])
    evaluation.add_argument("--runs", type=int, help="Corridas por caso (extracción: 1, recomendación: 3)")
    evaluation.add_argument("--tag", default="base",
                            help="Nombre de la medición, para comparar antes y después de un cambio")
    evaluation.add_argument("--few-shot", action="store_true",
                            help="Extraer con ejemplos resueltos en el prompt (úsalo con otra --tag)")
    evaluation.add_argument("--saved", action="store_true",
                            help="Calificar las extracciones ya guardadas, sin llamar a la IA")
    evaluation.add_argument("--only", help="Solo un caso: parte del nombre del PDF o la solicitud")
    evaluation.set_defaults(func=cmd_eval)

    args = parser.parse_args()
    if args.command in MULTI_COMPANY:
        return args.func(args)

    from app.companies import CompanyError, get_company, working_for
    try:
        init_db()
        chosen = get_company(args.company or get_settings().koti_company)
    except CompanyError as exc:
        print(f"ERROR: {exc}" + ("" if "varias" in str(exc) else " (¿ya corriste: python -m app.cli company init?)"))
        return 1
    with working_for(chosen):
        return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
