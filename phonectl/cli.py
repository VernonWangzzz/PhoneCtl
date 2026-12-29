"""phonectl 命令行入口。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from phonectl.config import Config, default_config
from phonectl.actions import tap_located
from phonectl.devices.pool import DevicePool
from phonectl.devices.drivers.wda import WdaDriver
from phonectl.models import Observation
from phonectl.perceive.base import LocateError
from phonectl.evidence.diff import diff_paths, render_diff_markdown
from phonectl.flows.engine import FlowEngine
from phonectl.flows.schema import FlowError, load_flows_file
from phonectl.perceive.chain import PerceiveChain
from phonectl.perceive.factory import build_chain as _build_chain
from phonectl.perceive.ocr import OcrPerceiver
from phonectl.perceive.template import TemplatePerceiver
from phonectl.perceive.tree import TreePerceiver
from phonectl.perceive.vlm import VlmPerceiver


def build_driver(cfg: Config) -> Any:
    from phonectl.devices.factory import default_driver

    return default_driver(cfg)


def build_chain(cfg: Config) -> PerceiveChain:
    """按配置装配降级链：tree → ocr → template → (vlm 显式开启时才加)。"""
    return _build_chain(cfg)


def first_device(driver: Any, want: str | None) -> str:
    if want:
        return want
    devices = driver.list_devices()
    if not devices:
        raise SystemExit("没有已连接设备（USB 连接、解锁、信任本电脑；或用 --device 指定）")
    return devices[0].id


def cmd_devices(args: argparse.Namespace, cfg: Config) -> int:
    driver = build_driver(cfg)
    pool = DevicePool([driver])
    devices = pool.refresh()
    if not devices:
        print("（无设备）")
        return 1
    for d in devices:
        print(f"{d.id}  {d.platform}  {d.state}  {d.name}")
    return 0


def cmd_observe(args: argparse.Namespace, cfg: Config) -> int:
    driver = build_driver(cfg)
    did = first_device(driver, args.device)
    obs: Observation = driver.observe(did)
    if args.json:
        print(obs.model_dump_json(indent=2))
        return 0
    print(f"device={obs.device_id} viewport={obs.width}x{obs.height} nodes={len(obs.nodes)}")
    print(f"shot={obs.shot_path}")
    print(f"text={obs.screen_text[:300]}")
    return 0


def _locate(args: argparse.Namespace, cfg: Config) -> tuple[Any, str, Observation, Any]:
    driver = build_driver(cfg)
    did = first_device(driver, args.device)
    obs = driver.observe(did)
    shot = None
    try:
        shot = driver.screenshot(did)
    except Exception:  # noqa: BLE001
        pass
    chain = build_chain(cfg)
    try:
        res = chain.locate(obs, shot, args.target, by=args.by)
    except LocateError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        raise SystemExit(2)
    return driver, did, obs, res


def cmd_find(args: argparse.Namespace, cfg: Config) -> int:
    _driver, _did, obs, res = _locate(args, cfg)
    payload = {
        "target": args.target,
        "text": res.text,
        "source": res.source,
        "confidence": res.confidence,
        "bbox": res.bbox.model_dump(),
        "center_px": [round(res.bbox.cx * (obs.width or 0)), round(res.bbox.cy * (obs.height or 0))],
        "viewport": [obs.width, obs.height],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_tap_text(args: argparse.Namespace, cfg: Config) -> int:
    driver = build_driver(cfg)
    did = first_device(driver, args.device)
    obs = driver.observe(did)
    shot = None
    try:
        shot = driver.screenshot(did)
    except Exception:  # noqa: BLE001
        pass
    chain = build_chain(cfg)
    try:
        res = tap_located(driver, chain, did, args.target, obs=obs, shot=shot, by=args.by)
    except LocateError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        raise SystemExit(2)
    print(f"✔ 点了 {res.text!r}（{res.source}, conf={res.confidence}, "
          f"bbox=({res.bbox.cx:.3f},{res.bbox.cy:.3f})）")
    return 0


def _flows_path(args: argparse.Namespace, cfg: Config) -> Any:
    raw = getattr(args, "flows", None)
    if raw:
        from pathlib import Path

        p = Path(raw).expanduser()
        return p if p.is_absolute() else (cfg.profiles_dir / p if not p.exists() else p)
    return cfg.profiles_dir / "flows.json"


def cmd_flows(args: argparse.Namespace, cfg: Config) -> int:
    path = _flows_path(args, cfg)
    if not path.exists():
        raise SystemExit(f"找不到流程文件: {path}")
    try:
        flows = load_flows_file(path)
    except FlowError as exc:
        raise SystemExit(f"流程校验失败: {exc}")
    for name, flow in flows.items():
        print(f"{name}: {flow.description}")
        for i, st in enumerate(flow.steps, 1):
            print(f"  {i:2d}. {st.op} {st.text}".rstrip())
    return 0


def cmd_flow_js(args: argparse.Namespace, cfg: Config) -> int:
    """流程 / 录制结果 → 主机侧 JS 脚本（phonectl host-js 可直接运行）。"""
    import json as _json

    from phonectl.flows.jsgen import JSGenError, flow_to_js_from_file

    path = _flows_path(args, cfg)
    if not path.exists():
        raise SystemExit(f"找不到流程文件: {path}")
    try:
        js = flow_to_js_from_file(path, args.flow)
    except JSGenError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    if args.out:
        from pathlib import Path

        out = Path(args.out).expanduser()
        out.write_text(js, encoding="utf-8")
        if args.json:
            print(_json.dumps({"flow": args.flow, "target": "host", "chars": len(js),
                               "out": str(out)}, ensure_ascii=False))
        else:
            print(f"✔ 已生成 {out}（{len(js)} 字符）")
        return 0
    if args.json:
        print(_json.dumps({"flow": args.flow, "target": "host", "chars": len(js), "out": None,
                           "source": js}, ensure_ascii=False))
    else:
        print(js, end="")
    return 0


def cmd_subcontrol(args: argparse.Namespace, cfg: Config) -> int:
    """分控侧：注册/心跳到主控，持续上报本机设备池（主控-分控桥）。"""
    import json as _json
    import socket as _socket

    from phonectl.subcontrols import (SubControlAgent, SubControlClientError,
                                     SubControlForwardError, forward_device_action)

    if getattr(args, "subcontrol_cmd", None) == "call":
        master_url = (args.master_url or os.environ.get("PHONECTL_SUBCONTROL_MASTER_URL", "")).strip()
        if not master_url:
            print("✘ 缺少 --master-url（或 PHONECTL_SUBCONTROL_MASTER_URL）", file=sys.stderr)
            return 2
        master_token = args.master_token if args.master_token is not None else os.environ.get("PHONECTL_SUBCONTROL_MASTER_TOKEN", "")
        try:
            params = _json.loads(args.params) if args.params else {}
            if not isinstance(params, dict):
                raise ValueError("--params 必须是 JSON 对象")
        except Exception as exc:  # noqa: BLE001
            print(f"✘ --params 解析失败: {exc}", file=sys.stderr)
            return 2
        try:
            res = forward_device_action(master_url, master_token, args.subcontrol_id, args.device,
                                        args.action, params, timeout_s=args.timeout)
        except SubControlForwardError as exc:
            print(f"✘ {exc.detail}", file=sys.stderr)
            return 1
        print(_json.dumps(res, ensure_ascii=False, indent=2) if not args.json else _json.dumps(res, ensure_ascii=False))
        return 0
    _sc_cmd = getattr(args, "subcontrol_cmd", None)
    master_url = (getattr(args, "master_url", None) or os.environ.get("PHONECTL_SUBCONTROL_MASTER_URL", "")).strip()
    _mt = getattr(args, "master_token", None)
    master_token = _mt if _mt is not None else os.environ.get("PHONECTL_SUBCONTROL_MASTER_TOKEN", "")
    if _sc_cmd in ("batch", "push-flow", "flow-run"):
        import json as _json
        import urllib.error
        import urllib.request

        def _sc_http(method: str, path: str, payload: Any | None, timeout: float) -> Any:
            url = master_url.rstrip("/") + path
            data = _json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
            headers = {"X-PhoneCtl-Token": master_token, "Content-Type": "application/json"}
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                raw = resp.read()
            return _json.loads(raw.decode("utf-8", "replace")) if raw else None

        def _devs(raw: str) -> list[str]:
            out = []
            for x in str(raw or "").split(","):
                s_ = x.strip()
                if s_ and s_ not in out:
                    out.append(s_)
            return out

        if not master_url:
            print("✘ 缺少 --master-url（或 PHONECTL_SUBCONTROL_MASTER_URL）", file=sys.stderr)
            return 2
        try:
            if _sc_cmd == "batch":
                try:
                    params = _json.loads(args.params) if args.params else {}
                    if not isinstance(params, dict):
                        raise ValueError("--params 必须是 JSON 对象")
                except Exception as exc:  # noqa: BLE001
                    print(f"✘ --params 解析失败: {exc}", file=sys.stderr)
                    return 2
                devs = _devs(args.devices)
                if not devs:
                    print("✘ --devices 需要逗号分隔设备 id", file=sys.stderr)
                    return 2
                payload = {"device_ids": devs, "action": args.action, "params": params,
                           "jitter_ms": int(args.jitter_ms), "max_workers": int(args.max_workers),
                           "timeout_s": float(args.timeout)}
                res = _sc_http("POST", f"/subcontrols/{args.subcontrol_id}/actions", payload,
                               float(args.timeout) + 10.0)
            elif _sc_cmd == "push-flow":
                fp = Path(args.file).expanduser()
                if not fp.is_file():
                    print(f"✘ 流程文件不存在: {fp}", file=sys.stderr)
                    return 2
                flow = _json.loads(fp.read_text(encoding="utf-8"))
                if not isinstance(flow, dict):
                    print("✘ --file 需为单个 flow JSON 对象", file=sys.stderr)
                    return 2
                payload = {"name": args.name or flow.get("name"), "flow": flow}
                res = _sc_http("POST", f"/subcontrols/{args.subcontrol_id}/flows", payload,
                               float(args.timeout))
            else:  # flow-run
                devs = _devs(args.devices)
                if not devs:
                    print("✘ --devices 需要逗号分隔设备 id", file=sys.stderr)
                    return 2
                variables: dict[str, str] = {}
                for item in args.var or []:
                    if "=" not in item:
                        print(f"✘ --var 需要 key=value: {item}", file=sys.stderr)
                        return 2
                    k, v = item.split("=", 1)
                    variables[k] = v
                payload = {"device_ids": devs, "vars": variables, "jitter_ms": int(args.jitter_ms),
                           "max_workers": int(args.max_workers), "timeout_s": float(args.timeout)}
                res = _sc_http("POST", f"/subcontrols/{args.subcontrol_id}/flows/{args.flow}/run",
                               payload, float(args.timeout) + 10.0)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            print(f"✘ HTTP {exc.code}: {detail}", file=sys.stderr)
            return 1
        except Exception as exc:  # noqa: BLE001
            print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        if getattr(args, "json", False):
            print(_json.dumps(res, ensure_ascii=False))
        else:
            if _sc_cmd == "batch":
                print(f"✔ batch {res.get('action')} total={res.get('total')} ok={res.get('succeeded')} "
                      f"failed={res.get('failed')}")
            elif _sc_cmd == "push-flow":
                print(f"✔ 已下发流程 {res.get('name')} → {args.subcontrol_id}")
            else:
                print(f"✔ 已提交批量运行 {args.flow} → {args.subcontrol_id}")
        if _sc_cmd == "batch":
            return 0 if bool(res.get("ok")) else 1
        return 0
    if _sc_cmd != "run":
        print("用法: phonectl subcontrol run --master-url URL --name NAME [--master-token T] [--url LOCAL] [--once] | "
              "phonectl subcontrol call --master-url URL --id SID --device DEV --action ACT [--params JSON] | "
              "phonectl subcontrol batch --id SID --devices d1,d2 --action tap [--params JSON] | "
              "phonectl subcontrol push-flow --id SID --file flow.json | "
              "phonectl subcontrol flow-run --id SID --flow NAME --devices d1,d2", file=sys.stderr)
        return 2
    master_url = (args.master_url or os.environ.get("PHONECTL_SUBCONTROL_MASTER_URL", "")).strip()
    if not master_url:
        print("✘ 缺少 --master-url（或 PHONECTL_SUBCONTROL_MASTER_URL）", file=sys.stderr)
        return 2
    master_token = args.master_token if args.master_token is not None else os.environ.get("PHONECTL_SUBCONTROL_MASTER_TOKEN", "")
    local_url = (args.url or os.environ.get("PHONECTL_SUBCONTROL_LOCAL_URL", "") or "http://127.0.0.1:8840").strip()
    local_token = args.local_token if args.local_token is not None else os.environ.get("PHONECTL_TOKEN", "")
    name = (args.name or f"{_socket.gethostname()}-subcontrol").strip()
    state_file = args.state_file or str(cfg.data_root / "subcontrol-client.json")
    agent = SubControlAgent(master_url, master_token, name, local_url, local_token=local_token,
                            state_file=state_file, interval=args.interval, timeout=args.timeout)
    try:
        if args.once:
            res = agent.run(once=True)
            if args.json:
                print(_json.dumps(res, ensure_ascii=False))
            else:
                print(f"✔ 心跳 ok id={res['subcontrol_id']} devices={res['devices_sent']}")
            return 0
        print(f"分控上报已启动：master={master_url} local={local_url} name={name} interval={agent.interval:g}s（Ctrl+C 退出）", flush=True)
        agent.run(once=False)
        return 0
    except KeyboardInterrupt:
        return 0
    except SubControlClientError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 1


def cmd_db_backup(args: argparse.Namespace, cfg: Config) -> int:
    """PostgreSQL 逻辑备份（zip + manifest，零外部二进制）。"""
    import json as _json
    import os as _os

    from phonectl.backup import BackupError
    from phonectl.pg_backup import create_pg_backup

    dsn = args.postgres or _os.environ.get("PHONECTL_POSTGRES_DSN") or ""
    if not dsn:
        print("no_postgres_dsn: 需要 --postgres 或 PHONECTL_POSTGRES_DSN", file=sys.stderr)
        return 2
    tables = [t.strip() for t in str(args.tables).split(",") if t.strip()] if args.tables else None
    try:
        res = create_pg_backup(dsn, args.out, schema=args.schema or "public", tables=tables)
    except BackupError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"PG 备份完成: {res['archive']}（schema={res['schema']}，{res['tables']} 表，{res['rows']} 行，{res['bytes']} 字节）")
    return 0


def cmd_db_restore(args: argparse.Namespace, cfg: Config) -> int:
    """PostgreSQL 逻辑恢复（校验 sha256，默认要求空表，--force 覆盖）。"""
    import json as _json
    import os as _os

    from phonectl.backup import BackupError
    from phonectl.pg_backup import restore_pg_backup

    dsn = args.postgres or _os.environ.get("PHONECTL_POSTGRES_DSN") or ""
    if not dsn:
        print("no_postgres_dsn: 需要 --postgres 或 PHONECTL_POSTGRES_DSN", file=sys.stderr)
        return 2
    try:
        res = restore_pg_backup(args.archive, dsn, force=bool(args.force), schema=args.schema)
    except BackupError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"PG 恢复完成: {res['rows']} 行 / {res['tables']} 表 → schema={res['schema']}（force={res['force']}）")
    return 0


def cmd_db_migrate_dir(args: argparse.Namespace, cfg: Config) -> int:
    """批量把目录下 SQLite 文件迁移到同一 Postgres schema（逐文件报告）。"""
    import json as _json

    from phonectl.pg_migrate import PostgresMigrateError, migrate_sqlite_dir

    if getattr(args, "db_cmd", None) != "migrate-dir":
        print("用法: phonectl db migrate-dir --sqlite-dir DIR --postgres DSN [--schema public] "
              "[--pattern '*.db'] [--if-exists fail|skip|drop] [--dry-run] [--json]", file=sys.stderr)
        return 2
    dsn = (args.postgres or os.environ.get("PHONECTL_POSTGRES_DSN", "")).strip()
    if not dsn and not args.dry_run:
        print("✘ 需要 --postgres 或 PHONECTL_POSTGRES_DSN（--dry-run 也要给 DSN 占位）", file=sys.stderr)
        return 2
    try:
        res = migrate_sqlite_dir(args.sqlite_dir, dsn, schema=args.schema, pattern=args.pattern,
                                 if_exists=args.if_exists, batch_size=args.batch_size,
                                 verify=not bool(args.no_verify), dry_run=bool(args.dry_run))
    except PostgresMigrateError as exc:
        print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"批量迁移 {res['dir']} → schema={res['schema']}：{res['migrated']} 成功 / {res['failed']} 失败 "
              f"（共 {res['files_total']} 文件{', dry-run' if res['dry_run'] else ''}）")
        for r in res["results"]:
            if r["ok"]:
                print(f"  ✔ {Path(r['file']).name}")
            else:
                print(f"  ✘ {Path(r['file']).name}: {r.get('error')}")
    return 0 if res["ok"] else 1


def cmd_db_migrate(args: argparse.Namespace, cfg: Config) -> int:
    """SQLite → PostgreSQL 一次性迁移（schema + data + 行数/摘要校验）。"""
    import json as _json

    from phonectl.pg_migrate import PostgresMigrateError, migrate_sqlite_to_postgres

    if getattr(args, "db_cmd", None) != "migrate":
        print("用法: phonectl db migrate --sqlite PATH --postgres DSN [--schema public] [--tables a,b] "
              "[--if-exists fail|skip|drop] [--dry-run] [--no-verify] [--json]", file=sys.stderr)
        return 2
    dsn = (args.postgres or os.environ.get("PHONECTL_POSTGRES_DSN", "")).strip()
    if not dsn and not args.dry_run:
        print("✘ 缺少 --postgres DSN（或 PHONECTL_POSTGRES_DSN）", file=sys.stderr)
        return 2
    tables = [t.strip() for t in (args.tables or "").split(",") if t.strip()] or None
    try:
        report = migrate_sqlite_to_postgres(
            args.sqlite, dsn, schema=args.schema, tables=tables, if_exists=args.if_exists,
            batch_size=args.batch_size, verify=not args.no_verify, dry_run=args.dry_run)
    except PostgresMigrateError as exc:
        if args.json:
            print(_json.dumps({"ok": False, "error": exc.code, "message": exc.message}, ensure_ascii=False))
        else:
            print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(report, ensure_ascii=False))
        return 0
    if report["dry_run"]:
        print(f"（dry-run）SQLite: {report['sqlite']} → Postgres schema {report['schema']}")
        for t in report["tables"]:
            print(f"  - {t['name']}: {t['rows']} 行，列 {len(t['columns'])}")
            print("    " + t["ddl"].replace("\n", "\n    "))
        return 0
    print(f"✔ 迁移完成 {report['sqlite']} → {report['postgres']} schema={report['schema']} verified={report['verified']}")
    for t in report["tables"]:
        if t["action"] == "skipped":
            print(f"  - {t['name']}: 跳过（表已存在）")
        else:
            print(f"  - {t['name']}: {t['action']} {t['rows_source']} 行 verify={t.get('verified')}")
    return 0


def cmd_gateway(args: argparse.Namespace, cfg: Config) -> int:
    """控制面 sticky 网关（多副本前置代理：Agent WS/设备 REST 固定到同一上游）。"""
    raw = args.upstreams or os.environ.get("PHONECTL_GATEWAY_UPSTREAMS", "")
    ups = [u.strip().rstrip("/") for u in raw.split(",") if u.strip()]
    if not ups:
        print("✘ 缺少 --upstreams（逗号分隔，如 http://127.0.0.1:8840,http://127.0.0.1:8841）"
              "或 PHONECTL_GATEWAY_UPSTREAMS", file=sys.stderr)
        return 2
    for u in ups:
        if not (u.startswith("http://") or u.startswith("https://")):
            print(f"✘ upstream 必须以 http:// 或 https:// 开头: {u}", file=sys.stderr)
            return 2
    import uvicorn

    from phonectl.coord import RedisClient, RedisError
    from phonectl.gateway import create_gateway_app
    from phonectl.tls import tls_uvicorn_kwargs

    redis_url = (args.redis_url or os.environ.get("PHONECTL_GATEWAY_REDIS_URL")
                 or os.environ.get("PHONECTL_REDIS_URL") or "").strip() or None
    if redis_url:
        try:
            RedisClient.from_url(redis_url)
        except RedisError as exc:
            print(f"✘ Redis 配置错误: {exc}", file=sys.stderr)
            return 2
    try:
        app = create_gateway_app(ups, health_interval=args.health_interval,
                                 health_timeout=args.health_timeout, request_timeout=args.timeout,
                                 redis_url=redis_url, route_ttl=args.route_ttl,
                                 route_refresh=args.route_refresh)
    except ValueError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    scheme = "https" if (os.environ.get("PHONECTL_TLS_CERT") and os.environ.get("PHONECTL_TLS_KEY")) else "http"
    store_note = "（路由表 Redis 共享）" if redis_url else "（路由表进程内）"
    print(f"phone-ctl sticky gateway on {scheme}://{args.host}:{args.port} → {', '.join(ups)}{store_note}", flush=True)
    try:
        tls = tls_uvicorn_kwargs()
    except ValueError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning", **tls)
    return 0


def cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    path = _flows_path(args, cfg)
    variables = {}
    for item in args.var or []:
        if "=" not in item:
            raise SystemExit(f"--var 需要 key=value: {item}")
        k, v = item.split("=", 1)
        variables[k] = v
    try:
        flows = load_flows_file(path, extra_vars=variables)
    except FlowError as exc:
        raise SystemExit(f"流程校验失败: {exc}")
    if args.flow not in flows:
        raise SystemExit(f"没有流程 {args.flow!r}（可选: {', '.join(flows) or '无'}）")
    driver = build_driver(cfg)
    did = first_device(driver, args.device)
    chain = build_chain(cfg)
    engine = FlowEngine(driver, chain, cfg)
    result = engine.run(did, flows[args.flow], variables)
    print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    print(f"报告: {cfg.runs_dir / result.run_id / 'report.md'}")
    return 0 if result.ok else 1


def cmd_diff(args: argparse.Namespace, cfg: Config) -> int:
    def resolve(p: str) -> Any:
        from pathlib import Path

        cand = cfg.runs_dir / p
        return cand if cand.exists() else Path(p).expanduser()

    result = diff_paths(resolve(args.run_a), resolve(args.run_b))
    print(render_diff_markdown(result))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _make_state(cfg: Config) -> Any:
    from phonectl.service import AppState

    return AppState(cfg)


def _probe_url(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            body = r.read(300).decode("utf-8", "replace")
            return r.status == 200, f"HTTP {r.status} {body[:120]}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def cmd_backup(args: argparse.Namespace, cfg: Config) -> int:
    """备份数据目录（SQLite 一致性快照 + 配置 JSON，zip + manifest）。"""
    import json as _json

    from phonectl.backup import BackupError, create_backup

    data_dir = Path(args.data_dir).expanduser() if getattr(args, "data_dir", None) else cfg.data_root
    try:
        res = create_backup(data_dir, args.out, include_token=bool(args.include_token),
                            include_runs=bool(args.include_runs))
    except BackupError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"备份完成: {res['archive']}（{res['files']} 文件，{res['bytes']} 字节，token={res['include_token']}，runs={res['include_runs']}）")
    return 0


def cmd_restore(args: argparse.Namespace, cfg: Config) -> int:
    import json as _json

    from phonectl.backup import BackupError, restore_backup

    data_dir = Path(args.data_dir).expanduser() if getattr(args, "data_dir", None) else cfg.data_root
    try:
        res = restore_backup(args.archive, data_dir, force=bool(args.force))
    except BackupError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"恢复完成: {res['restored']} 个文件 → {res['target']}")
    return 0


def cmd_diag(args: argparse.Namespace, cfg: Config) -> int:
    import json as _json

    from phonectl.backup import collect_diag

    data_dir = Path(args.data_dir).expanduser() if getattr(args, "data_dir", None) else cfg.data_root
    logs = list(args.log or [])
    res = collect_diag(data_dir, args.out, logs=logs, probe=bool(args.probe))
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"诊断包: {res['archive']}（{res['bytes']} 字节；DB {res['databases']} 个，异常 {len(res['db_bad'])} 个；日志 {len(res['logs'])} 个）")
    return 0


def cmd_upgrade(args: argparse.Namespace, cfg: Config) -> int:
    """升级检查（离线 release manifest，只读）与数据目录迁移（幂等，迁移前自动备份）。"""
    import json as _json

    from phonectl.upgrade import UpgradeError, check_update, load_manifest, migrate_targets

    if args.check:
        try:
            manifest = load_manifest(args.manifest)
            res = check_update(manifest)
        except UpgradeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        print(f"当前版本: {res['current']}  最新版本: {res['latest']}")
        if res["up_to_date"]:
            print("状态: 已是最新版本")
        else:
            tag = "可直接升级" if res["compatible"] else f"需先升级到 ≥{res['min_version']} 的版本再升到 {res['latest']}"
            print(f"状态: 有可用更新（{tag}）")
        if res["notes"]:
            print(f"说明: {res['notes']}")
        art = res.get("artifact")
        if art:
            print(f"产物({art['platform']}): {art['url']}" + (f" sha256={art['sha256']}" if art.get("sha256") else ""))
        else:
            print(f"产物: 当前平台 {res['platform']} 未在 manifest.downloads 中提供")
        print("提示: 本命令只检查不自动安装；可先执行 `phonectl upgrade --migrate` 迁移数据目录（默认自动备份）")
        return 0
    import os as _os

    _dsn = getattr(args, "postgres", None) or (
        _os.environ.get("PHONECTL_POSTGRES_DSN", "")
        if _os.environ.get("PHONECTL_DB_BACKEND") == "postgres" else "")
    if _dsn:
        from phonectl.upgrade import migrate_postgres

        try:
            pres = migrate_postgres(_dsn, dry_run=bool(args.dry_run), backup=not bool(args.no_backup))
        except UpgradeError as exc:
            print(f"{exc.code}: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(_json.dumps(pres, ensure_ascii=False, indent=2))
        else:
            mode = "dry-run" if pres["dry_run"] else f"已应用 {pres['applied_total']} 项新表/迁移"
            print(f"✔ PostgreSQL schema={pres['schema']}（{mode}）")
            if pres.get("backup"):
                print(f"  备份: {pres['backup']['archive']}（{pres['backup']['tables']} 表，{pres['backup']['rows']} 行）")
            if pres["missing_tables"]:
                print(f"  缺少表: {', '.join(pres['missing_tables'])}")
            for e in pres["errors"]:
                print(f"  ✘ {e['store']}: {e['error']}")
        return 0 if pres["ok"] else 1
    targets = [args.data_dir] if args.data_dir else [cfg.data_root, args.services_dir]
    try:
        res = migrate_targets(targets, dry_run=bool(args.dry_run), backup=not bool(args.no_backup))
    except UpgradeError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for t in res["targets"]:
            d = t["data_dir"]
            if t.get("skipped"):
                print(f"· {d}：不存在，跳过")
                continue
            if t.get("error"):
                print(f"✘ {d}：{t['error']}")
                continue
            b = t.get("backup")
            mode = "dry-run" if t.get("dry_run") else f"已应用 {t.get('applied_total', 0)} 项迁移"
            extra = f" 备份: {b['archive']}（{b['files']} 文件）" if b else ""
            print(f"✔ {d}（{mode}）{extra}")
            for db in t.get("databases", []):
                if db.get("error"):
                    print(f"  ✘ {db['name']}: {db['error']} (integrity={db['integrity']})")
                else:
                    bits = []
                    if db["applied"]:
                        bits.append("已迁移 " + ",".join(db["applied"]))
                    if db["pending"]:
                        bits.append("待迁移 " + ",".join(db["pending"]))
                    if not bits:
                        bits.append("无需迁移")
                    print(f"  · {db['name']}: {'; '.join(bits)} (integrity={db['integrity']})")
        print(f"合计: 已应用 {res['applied_total']} 项，待迁移 {res['pending_total']} 项，{'dry-run' if res['dry_run'] else '完成'}")
    return 0 if res["ok"] else 1


def cmd_host_js(args: argparse.Namespace, cfg: Config) -> int:
    """主机侧 JS（Node 跑脚本，驱动本机连接的设备；不需要 Agent）。"""
    import json as _json

    from phonectl.js_host import HostJsError, HostJsRunner

    source = args.source
    if args.file:
        try:
            source = Path(args.file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"✘ 读取脚本失败: {exc}", file=sys.stderr)
            return 2
    if source is None:
        if sys.stdin.isatty():
            print("需要 --file / --source，或从 stdin 传入脚本", file=sys.stderr)
            return 2
        source = sys.stdin.read()
    try:
        params = _json.loads(args.params) if args.params else None
    except Exception as exc:  # noqa: BLE001
        print(f"✘ --params 不是合法 JSON: {exc}", file=sys.stderr)
        return 2
    state = _make_state(cfg)
    try:
        dev = state.device_id(getattr(args, "device", None))
        runner = HostJsRunner(state, dev, timeout=float(args.timeout))
        res = runner.run(source, params=params)
    except HostJsError as exc:
        print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for line in res["logs"]:
        print(f"[log] {line}")
    if args.json:
        print(_json.dumps(res, ensure_ascii=False, indent=2))
    elif res["ok"]:
        print(f"ok result={_json.dumps(res['result'], ensure_ascii=False)} "
              f"duration_ms={res['duration_ms']} rpcs={res['rpcs']}")
    else:
        print(f"✘ {res['error']}", file=sys.stderr)
    return 0 if res["ok"] else 1


def cmd_setup(args: argparse.Namespace, cfg: Config) -> int:
    """首次启动向导：检查环境、初始化数据目录/token（幂等，不覆盖已有 token）。

    环境检查项来自 `phonectl.doctor.collect_checks`（与 `GET /client/status` 共用一份实现）。
    """
    from phonectl import doctor
    from phonectl.server.security import ensure_token

    data_dir = Path(args.data_dir).expanduser() if args.data_dir else cfg.data_root
    vision_url = (args.vision_url or cfg.vision_url or os.environ.get("PHONECTL_VISION_URL") or "").strip()
    if not args.non_interactive and not args.check and not args.json and sys.stdin.isatty() and not vision_url:
        try:
            vision_url = input("视觉服务地址（可留空直接回车，例如 http://127.0.0.1:8850）: ").strip()
        except EOFError:
            vision_url = ""
    cfg_for_checks = Config(data_root=data_dir, vision_url=vision_url) if data_dir != cfg.data_root else cfg
    doc = doctor.collect_checks(cfg_for_checks, vision_url=vision_url, probe_wda=True)
    checks: list[dict[str, Any]] = list(doc["checks"])

    token_info: dict[str, Any] = {"configured": False, "created": False, "source": "", "length": 0, "head": ""}
    initialized = False
    setup_file = data_dir / "setup.json"
    if not args.check:
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            for sub in ("runs", "templates", "profiles"):
                (data_dir / sub).mkdir(parents=True, exist_ok=True)
            if args.token:
                tok = str(args.token)
                (data_dir / "token").write_text(tok, encoding="utf-8")
                try:
                    os.chmod(data_dir / "token", 0o600)
                except OSError:
                    pass
                token_info = {"configured": True, "created": True, "source": "args", "length": len(tok),
                              "head": tok[:4] + "…"}
            elif os.environ.get("PHONECTL_TOKEN"):
                tok = os.environ["PHONECTL_TOKEN"]
                token_info = {"configured": True, "created": False, "source": "env", "length": len(tok),
                              "head": tok[:4] + "…"}
            else:
                existed = (data_dir / "token").exists()
                tok = ensure_token(Config(data_root=data_dir, token=""))
                token_info = {"configured": True, "created": not existed, "source": "file",
                              "length": len(tok), "head": tok[:4] + "…"}
            initialized = True
        except Exception as exc:  # noqa: BLE001
            checks.append({"name": "init", "ok": False, "required": True, "detail": f"{type(exc).__name__}: {exc}",
                           "hint": "", "supported": True, "label": "init"})
    else:
        eff = args.token or os.environ.get("PHONECTL_TOKEN") or ""
        token_file = data_dir / "token"
        if eff:
            token_info = {"configured": True, "created": False, "source": "args/env", "length": len(eff),
                          "head": eff[:4] + "…"}
        elif token_file.exists():
            tok = token_file.read_text(encoding="utf-8").strip()
            token_info = {"configured": bool(tok), "created": False, "source": "file", "length": len(tok),
                          "head": tok[:4] + "…" if tok else ""}
        else:
            token_info = {"configured": False, "created": False, "source": "", "length": 0, "head": ""}

    required_ok = all(c["ok"] for c in checks if c["required"])
    result = {
        "ok": required_ok, "version": doctor.VERSION, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data_dir": str(data_dir), "vision_url": vision_url, "token": token_info,
        "checks": checks, "initialized": initialized, "setup_file": str(setup_file),
    }
    if not args.check and initialized and required_ok:
        try:
            exists = json.loads(setup_file.read_text(encoding="utf-8")) if setup_file.exists() else {}
        except Exception:  # noqa: BLE001
            exists = {}
        exists.update({"version": doctor.VERSION, "initialized_at": exists.get("initialized_at") or result["checked_at"],
                       "last_setup_at": result["checked_at"], "data_dir": str(data_dir),
                       "vision_url": vision_url, "token_configured": True})
        setup_file.write_text(json.dumps(exists, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"phone-ctl 首次启动向导（{'仅检查' if args.check else '初始化/检查'}）")
        print(f"数据目录: {data_dir}")
        print(f"Token: {'已配置' if token_info['configured'] else '未配置'}（来源 {token_info['source'] or '无'}，长度 {token_info['length']}）")
        print(f"视觉服务: {vision_url or '未配置（可选）'}")
        for c in checks:
            if not c.get("supported", True):
                mark = "➖"
            else:
                mark = "✅" if c["ok"] else ("❌" if c["required"] else "⚠️")
            hint = f"  → {c['hint']}" if (c.get("hint") and not c["ok"]) else ""
            print(f"  {mark} {c['name']}: {c['detail']}{hint}")
        if initialized:
            print(f"已写入 {setup_file}")
        if not required_ok:
            print("存在必需项失败，请修复后重试。")
        else:
            print("完成。启动控制面：python -m phonectl serve  （或双击 PhoneCtl.app）")
    return 0 if required_ok else 1


def _print_checks(checks: list[dict[str, Any]]) -> None:
    for c in checks:
        if not c.get("supported", True):
            mark = "➖"
        else:
            mark = "✅" if c["ok"] else ("❌" if c["required"] else "⚠️")
        hint = f"  → {c['hint']}" if (c.get("hint") and not c["ok"]) else ""
        print(f"  {mark} {c['name']}: {c['detail']}{hint}")


def cmd_client(args: argparse.Namespace, cfg: Config) -> int:
    """桌面客户端命令组：launch / status / doctor / open / stop / restart / logs / install-deps。"""
    from phonectl import client_cmd

    action = getattr(args, "action", None) or "launch"
    j = bool(getattr(args, "json", False))

    if action in ("launch", "start"):
        from phonectl.client_launcher import launch

        res = launch(cfg, url=getattr(args, "url", None), open_browser=not getattr(args, "no_browser", False))
        if j:
            print(json.dumps(res, ensure_ascii=False))
        elif res.get("ok"):
            print(f"✔ {client_cmd.mask_token(res['url'])}")
        else:
            print(f"✘ {res.get('error', '启动失败')}", file=sys.stderr)
        return 0 if res.get("ok") else 1

    if action == "status":
        res = client_cmd.cmd_status(cfg)
        if j:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"PhoneCtl {res['version']}（{'打包运行时' if res['frozen'] else '源码/仓库模式'}）  {res['data_root']}")
            print(f"Token: {'已配置' if res['token_configured'] else '未配置'}   "
                  f"更新: {'有 ' + res['update']['latest'] if res['update']['available'] else '无/未检查'}")
            print(f"AI: {'已配置（尾号 …' + res['llm']['key_tail'] + '）' if res['llm']['configured'] else '未配置'}")
            _print_checks(res["checks"])
        return 0

    if action == "doctor":
        res = client_cmd.cmd_doctor(cfg)
        if j:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"环境自检（{'通过' if res['ok'] else '必需项失败'}）")
            _print_checks(res["checks"])
        return 0 if res["ok"] else 1

    if action == "open":
        res = client_cmd.cmd_open(cfg, no_browser=bool(getattr(args, "no_browser", False)))
        if j:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"✔ 已打开 {res['url']}" if res["opened"] else res["url"])
        return 0

    if action == "stop":
        res = client_cmd.cmd_stop(cfg)
        if j:
            print(json.dumps(res, ensure_ascii=False))
        elif res["ok"]:
            print(f"✔ 已停止控制面（端口 {res['port']}，pid {res['killed']}）")
        elif res.get("error") == "not_running":
            print(f"✘ 没有在运行的控制面（端口 {res['port']} 无监听）", file=sys.stderr)
        else:
            print(f"✘ 停止失败：仍在监听 {res['remaining']}（端口 {res['port']}）", file=sys.stderr)
        return 0 if res.get("ok") else 1

    if action == "restart":
        res = client_cmd.cmd_restart(cfg)
        if j:
            print(json.dumps(res, ensure_ascii=False))
        elif res["ok"]:
            print(f"✔ 已重启（pid {res.get('pid')}）→ {res['url']}")
        else:
            print(f"✘ 重启失败: {res.get('error', '未知')}", file=sys.stderr)
        return 0 if res.get("ok") else 1

    if action == "logs":
        res = client_cmd.cmd_logs(cfg, lines=int(getattr(args, "lines", 50) or 50))
        if j:
            print(json.dumps(res, ensure_ascii=False))
        elif res["ok"]:
            print(res["text"])
        else:
            print(f"✘ {res.get('error')}（{res.get('path')}）", file=sys.stderr)
        return 0 if res["ok"] else 1

    if action == "update":
        from phonectl import client_update, platforms

        mode = "apply" if getattr(args, "apply", False) else ("download" if getattr(args, "download", False) else "check")
        try:
            res = client_update.check(manifest_src=(getattr(args, "manifest", None) or None))
        except client_update.UpdateError as exc:
            if j:
                print(json.dumps({"ok": False, "error": exc.code, "message": exc.message}, ensure_ascii=False))
            else:
                print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
            return 2
        if mode == "check":
            if j:
                print(json.dumps(res, ensure_ascii=False))
            elif res.get("update_available"):
                print(f"有更新：{res['current']} → {res['latest']}" + (f"（{res.get('notes')}）" if res.get("notes") else ""))
            else:
                print(f"已是最新（{res['current']}）")
            if not j:
                art = res.get("artifact")
                if art:
                    print(f"  产物 {res['platform']}: {art.get('url')}  size={art.get('size')}  sha256={str(art.get('sha256') or '')[:12]}…")
                else:
                    print(f"  manifest 里没有 {res['platform']} 的产物")
            return 0
        if mode == "download":
            art = res.get("artifact")
            if not art:
                msg = f"manifest 里没有 {res['platform']} 的下载地址"
                if j:
                    print(json.dumps({"ok": False, "error": "no_artifact", "message": msg}, ensure_ascii=False))
                else:
                    print(f"✘ {msg}", file=sys.stderr)
                return 1

            _seen = {"pct": -1}

            def _prog(got: int, tot: int | None) -> None:
                if not j and tot:
                    pct = int(got * 100 / tot)
                    if pct != _seen["pct"]:
                        _seen["pct"] = pct
                        print(f"\r  下载中 {pct}%（{got}/{tot}）", end="", flush=True)

            try:
                dl = client_update.download(art, getattr(args, "out", None) or None,
                                            base=str(res.get("source") or ""), progress=_prog)
            except client_update.UpdateError as exc:
                if not j:
                    print()
                    print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
                else:
                    print(json.dumps({"ok": False, "error": exc.code, "message": exc.message}, ensure_ascii=False))
                return 1
            if j:
                print(json.dumps(dl, ensure_ascii=False))
            else:
                print(f"\n✔ 已下载并通过 sha256/大小校验：{dl['path']}（{dl['size']} 字节）")
            return 0
        # apply
        dmg = getattr(args, "dmg", None)
        if not dmg and getattr(args, "out", None):
            from phonectl.client_update import _filename_from_url

            art = res.get("artifact") or {}
            cand = Path(args.out).expanduser()
            if cand.is_file():
                dmg = str(cand)
            elif art.get("url"):
                cand2 = cand / _filename_from_url(str(art["url"]))
                if cand2.is_file():
                    dmg = str(cand2)
        if not dmg:
            from phonectl.client_update import _filename_from_url

            art = res.get("artifact") or {}
            if art.get("url"):
                cand = Path.home() / "Downloads" / _filename_from_url(str(art["url"]))
                if cand.is_file():
                    dmg = str(cand)
        if not dmg:
            msg = "找不到安装包：先 `phonectl client update --download`，或 --dmg <path> 指定"
            if j:
                print(json.dumps({"ok": False, "error": "no_package", "message": msg}, ensure_ascii=False))
            else:
                print(f"✘ {msg}", file=sys.stderr)
            return 1
        if not platforms.is_frozen() and not getattr(args, "force", False):
            msg = "仅打包后的 PhoneCtl 客户端能自替换安装（源码模式请用 --download 后手工安装；测试可加 --force）"
            if j:
                print(json.dumps({"ok": False, "error": "not_packaged", "message": msg}, ensure_ascii=False))
            else:
                print(f"✘ {msg}", file=sys.stderr)
            return 2
        pids = platforms.pids_on_port(int(getattr(cfg, "http_port", 8840) or 8840))
        try:
            res2 = client_update.apply_update_package(dmg, data_dir=Path(cfg.data_root), wait_pids=pids,
                                              target_dir=Path(args.target_dir) if getattr(args, "target_dir", None) else None)
        except client_update.UpdateError as exc:
            if j:
                print(json.dumps({"ok": False, "error": exc.code, "message": exc.message}, ensure_ascii=False))
            else:
                print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        if pids:
            res2["stopped"] = client_cmd.cmd_stop(cfg)
        if j:
            print(json.dumps(res2, ensure_ascii=False))
        else:
            print(f"✔ 已排入更新交接脚本：{res2['script']}")
            print(f"  目标：{res2['target']}")
            print(f"  日志：{res2['log']}")
            for w in res2.get("warnings") or []:
                print(f"  ⚠ {w}")
            print("  旧进程退出后会自动替换并重新打开")
        return 0

    if action == "install-deps":
        from phonectl import client_deps

        only = [s.strip() for s in (getattr(args, "only", "") or "").split(",") if s.strip()] or None
        res = client_deps.install(only, yes=bool(getattr(args, "yes", False)))
        if j:
            print(json.dumps(res, ensure_ascii=False))
        else:
            if res["platform"] != "darwin":
                print(f"✘ {res['notes'][0] if res['notes'] else '仅支持 macOS'}", file=sys.stderr)
                return 2
            if not res["brew"]:
                print("⚠ 未找到 Homebrew（brew）。可直接下载官方包：")
                for u in res["urls"]:
                    print(f"  - {u['label']}: {u['url']}")
                return 2
            if getattr(args, "yes", False):
                for s in res["steps"]:
                    mark = "✔" if s["rc"] == 0 else "✘"
                    print(f"  {mark} {s['name']}: {s['cmd']} (rc={s['rc']})")
            else:
                print("将执行（加 --yes 才会真的安装）：")
                for s in res["steps"]:
                    print(f"  $ {s['cmd']}")
        if not res["brew"]:
            return 2
        return 0 if res["ok"] else 1

    print(f"✘ 未知 client 动作: {action}", file=sys.stderr)
    return 2


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    import uvicorn

    from phonectl.server.app import create_app
    from phonectl.server.security import ensure_token

    token = ensure_token(cfg)
    from phonectl import embedded_vision

    vres = embedded_vision.maybe_start(cfg)
    if vres.get("started"):
        print(f"phone-ctl vision(内置): {vres['url']}  （{vres.get('reason', '')}）", flush=True)
    state = _make_state(cfg)
    app = create_app(state, token)
    from phonectl.tls import tls_uvicorn_kwargs

    try:
        tls = tls_uvicorn_kwargs()
    except ValueError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    scheme = "https" if tls else "http"
    print(f"phone-ctl HTTP: {scheme}://{cfg.host}:{cfg.http_port}/  （token 已配置：{'是' if token else '否'}）",
          flush=True)
    uvicorn.run(app, host=cfg.host, port=cfg.http_port, log_level="warning", **tls)
    return 0


def cmd_mcp(args: argparse.Namespace, cfg: Config) -> int:
    from phonectl.server.mcp import build_mcp, run_mcp_http

    state = _make_state(cfg)
    server = build_mcp(state)
    print(f"phone-ctl MCP: http://{cfg.host}:{cfg.mcp_port}/mcp"
          + ("（需 X-PhoneCtl-Token）" if cfg.token else "（未配置 PHONECTL_TOKEN：不鉴权）"))
    run_mcp_http(server, host=cfg.host, port=cfg.mcp_port, token=cfg.token)
    return 0


def _parse_vars(items: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--var 需要 key=value: {item}")
        k, v = item.split("=", 1)
        out[k] = v
    return out


def _parse_flow_map(items: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in (items or "").replace(";", ",").split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise SystemExit(f"--flow-map 需要 platform=flow，逗号分隔: {item}")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def cmd_fanout(args: argparse.Namespace, cfg: Config) -> int:
    flow_map = _parse_flow_map(getattr(args, "flow_map", None))
    if not args.flow and not flow_map:
        raise SystemExit("fanout 需要 --flow 或 --flow-map（如 ios=ios-settings,android=android-settings）")
    state = _make_state(cfg)
    state.refresh_devices()
    device_ids = args.devices or None
    try:
        results = state.fanout(args.flow or "", device_ids, _parse_vars(args.var),
                               flows=args.flows, max_workers=args.max_workers,
                               flow_map=flow_map or None)
    except FlowError as exc:
        raise SystemExit(f"✘ {exc}")
    if not results:
        print("（没有设备可跑）")
        return 1
    for r in results:
        mark = "✔" if r.ok else "✘"
        print(f"{mark} {r.device_id}  {r.flow}  {r.run_id}  {'' if r.ok else r.error}")
    return 0 if all(r.ok for r in results) else 1


def _scheduler_tenant_store() -> Any:
    """独立调度进程的租户库：优先 env PHONECTL_TENANT_DB / PHONECTL_CLOUD_DB；未配置返回 None。"""
    import os

    tdb = os.environ.get("PHONECTL_TENANT_DB") or os.environ.get("PHONECTL_CLOUD_DB")
    if not tdb:
        return None
    from services.cloud.tenant_store import TenantStore

    return TenantStore(tdb)


def cmd_schedule(args: argparse.Namespace, cfg: Config) -> int:
    from phonectl.scheduler.ai_task import fire_schedule
    from phonectl.scheduler.jobs import ScheduleError, SchedulerService

    def fire(rec: dict[str, Any]) -> Any:
        return fire_schedule(cfg, rec, tenant_store=_scheduler_tenant_store())

    svc = SchedulerService(cfg.data_root / "schedules.db", fire)
    try:
        if args.action == "add":
            is_ai = bool(getattr(args, "ai", False) or getattr(args, "goal", "") or getattr(args, "template", None))
            if is_ai:
                selector: object = None
                if getattr(args, "all_devices", False):
                    selector = "all"
                elif getattr(args, "group", None):
                    selector = f"group:{args.group}"
                elif getattr(args, "devices", None):
                    selector = args.devices
                rec = svc.add_ai(
                    args.name, getattr(args, "goal", "") or "",
                    template=getattr(args, "template", None), devices=selector,
                    dry_run=bool(getattr(args, "dry_run", False)),
                    max_steps=int(getattr(args, "ai_max_steps", 8)),
                    max_tokens=int(getattr(args, "max_tokens", 0)),
                    max_devices=int(getattr(args, "max_devices", 8)),
                    cron=args.cron, interval=args.interval,
                )
                p = rec.get("payload") or {}
                print(f"✔ 已添加定时 AI 任务 {rec['name']}（{args.cron or f'每 {args.interval}s'}，"
                      f"goal={p.get('goal') or p.get('template')}，dry_run={p.get('dry_run')}；需 `phonectl schedule start` 才会触发）")
            else:
                if not args.flow:
                    raise ScheduleError("流程定时任务需要 --flow（AI 任务用 --ai/--goal/--template）")
                rec = svc.add(args.name, args.flow, device_id=args.device, cron=args.cron,
                              interval=args.interval, flows=args.flows, variables=_parse_vars(args.var))
                print(f"✔ 已添加定时任务 {rec['name']}（需 `phonectl schedule start` 才会真正触发）")
        elif args.action == "list":
            for r in svc.list():
                when = r.get("cron") or f"每 {r.get('interval')}s"
                if r.get("kind") == "ai":
                    p = r.get("payload") or {}
                    desc = f"ai:{p.get('template') or p.get('goal')}" + (" dry-run" if p.get("dry_run") else "")
                else:
                    desc = f"flow:{r.get('flow')}"
                print(f"{r['name']}\t{desc}\t{when}\tlast={r.get('last_run_at')}\tok={r.get('last_ok')}")
        elif args.action == "remove":
            print("✔ 已删除" if svc.remove(args.name) else "（不存在）")
    except ScheduleError as exc:
        raise SystemExit(str(exc))
    finally:
        svc.store.close()
    return 0


def cmd_schedule_start(args: argparse.Namespace, cfg: Config) -> int:
    import time

    from phonectl.coord import RedisError, scheduler_leader_lock
    from phonectl.scheduler.leader import SchedulerSupervisor

    try:
        lock = scheduler_leader_lock()
    except RedisError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    sup = SchedulerSupervisor(cfg, lock=lock)
    if lock is not None:
        print(f"调度器 leader 选举已启用（key={lock.key}, ttl_ms={lock.ttl_ms}, member={lock.member}）")
    else:
        print("phone-ctl 调度器已启动（Ctrl+C 退出）")
    if _scheduler_tenant_store() is None:
        print("提示：未设置 PHONECTL_TENANT_DB/PHONECTL_CLOUD_DB，租户定时任务会以 tenant_store_required 失败（fail-closed）")
    last = ""
    try:
        while True:
            try:
                ev = sup.tick()
            except RedisError as exc:
                ev = "redis_error"
                print(f"⚠ Redis 错误（按 follower 处理，下个 tick 重试）: {exc}", file=sys.stderr)
            if ev != last:
                if ev == "promoted":
                    print("✔ 已获得 leader，调度器启动")
                elif ev == "follower":
                    print("… follower 待命（另一实例为 leader）", file=sys.stderr)
                elif ev == "demoted":
                    print("… leader 租约丢失，已停止调度器并降级为 follower", file=sys.stderr)
                last = ev if ev in ("promoted", "follower") else last
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        sup.shutdown()
    return 0


def cmd_mcp_call(args: argparse.Namespace, cfg: Config) -> int:
    """调用第三方 MCP stdio server：--list 列出工具，或 --tool 名称 --args JSON 调用。"""
    from phonectl.mcp_client import McpClientError, McpStdioClient

    try:
        arguments = json.loads(args.args) if args.args else {}
        if not isinstance(arguments, dict):
            raise ValueError("--args 必须是 JSON 对象")
    except Exception as exc:  # noqa: BLE001
        print(f"✘ --args 解析失败: {exc}", file=sys.stderr)
        return 2
    try:
        with McpStdioClient(args.cmd, timeout=float(args.timeout), framing=args.framing) as client:
            info = client.initialize()
            if args.list or not args.tool:
                tools = client.list_tools()
                print(f"server: {json.dumps((info or {}).get('serverInfo') or {}, ensure_ascii=False)}")
                for t in tools:
                    desc = (t.get("description") or "").replace("\n", " ")[:100]
                    print(f"{t.get('name')}\t{desc}")
                return 0
            result = client.call_tool(args.tool, arguments, timeout=float(args.timeout))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except McpClientError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 1


def cmd_market(args: argparse.Namespace, cfg: Config) -> int:
    """脚本市场最小闭环（本地 SQLite）：upload/list/show/review/version/download/delete/stats。"""
    import json as _json

    from services.market.store import MarketError, MarketStore

    db = Path(args.db) if getattr(args, "db", None) else cfg.data_root / "market.db"
    store = MarketStore(db)
    try:
        if args.action == "upload":
            content = Path(args.file).read_text(encoding="utf-8")
            filename = args.filename or Path(args.file).name
            item = store.create_listing(args.name or "", content, description=args.description or "",
                                        category=args.category or "script", version=args.version or "1.0.0",
                                        filename=filename, price_cents=args.price_cents or 0,
                                        author=args.author or "")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "list":
            res = store.list_listings(status=args.status, q=args.q, category=args.category,
                                      limit=args.limit or 50, offset=args.offset or 0)
            print(_json.dumps(res, ensure_ascii=False, indent=2))
        elif args.action == "show":
            item = store.get_listing(args.id or "", include_content=True, include_versions=True)
            if item is None:
                print("not_found"); return 1
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "review":
            item = store.review(args.id or "", args.review_action or "", reason=args.reason or "",
                                reviewer=args.reviewer or "admin")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "version":
            content = Path(args.file).read_text(encoding="utf-8")
            item = store.add_version(args.id or "", content, args.version or "",
                                     filename=args.filename, changelog=args.changelog or "")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "download":
            item = store.download(args.id or "", actor=args.actor or "cli")
            if args.out:
                Path(args.out).write_text(item["content"], encoding="utf-8")
                print(_json.dumps({"id": item["id"], "version": item["version"], "sha256": item["sha256"],
                                   "channel": item.get("channel", "stable"),
                                   "downloads": item["downloads"], "out": args.out}, ensure_ascii=False, indent=2))
            else:
                print(item["content"], end="")
        elif args.action == "canary":
            content = Path(args.file).read_text(encoding="utf-8")
            item = store.set_canary(args.id or "", content, args.version or "",
                                    filename=args.filename, percent=args.percent if args.percent is not None else 10,
                                    changelog=args.changelog or "")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "canary-review":
            item = store.review_canary(args.id or "", args.review_action or "", reason=args.reason or "",
                                       reviewer=args.reviewer or "admin")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "canary-percent":
            item = store.set_canary_percent(args.id or "", args.percent if args.percent is not None else 0)
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "canary-promote":
            item = store.promote_canary(args.id or "")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "canary-abort":
            item = store.abort_canary(args.id or "")
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "rollback":
            item = store.rollback_listing(args.id or "", args.version)
            print(_json.dumps(item, ensure_ascii=False, indent=2))
        elif args.action == "delete":
            ok = store.delete_listing(args.id or "")
            print(_json.dumps({"ok": ok, "id": args.id}, ensure_ascii=False))
            return 0 if ok else 1
        elif args.action == "stats":
            print(_json.dumps(store.stats(), ensure_ascii=False, indent=2))
        return 0
    except MarketError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1


def cmd_billing(args: argparse.Namespace, cfg: Config) -> int:
    """计费/卡密/订单/账本（本地 SQLite + 租户库）。"""
    import json as _json

    from services.billing.store import BillingError, BillingStore
    from services.cloud.tenant_store import TenantError, TenantStore

    bdb = Path(args.db) if getattr(args, "db", None) else cfg.data_root / "billing.db"
    tdb = Path(args.tenant_db) if getattr(args, "tenant_db", None) else cfg.data_root / "tenants.db"
    store = BillingStore(bdb)
    tenants = TenantStore(tdb)
    try:
        if args.action == "plans":
            print(_json.dumps(store.list_plans(), ensure_ascii=False, indent=2))
        elif args.action == "plan-set":
            plan = {
                "id": args.plan or "", "name": args.name or (args.plan or ""),
                "price_cents": args.price_cents, "days": args.days,
                "max_devices": args.max_devices, "max_concurrency": args.max_concurrency,
                "max_tasks_per_day": args.max_tasks_per_day, "description": args.description or "",
            }
            print(_json.dumps(store.upsert_plan(plan), ensure_ascii=False, indent=2))
        elif args.action == "cards-gen":
            out = store.generate_cards(args.plan or "", args.count, days=args.days, batch=args.batch, note=args.note)
            print("★ 卡密明文只显示这一次，请立即保存（库中只存哈希）：")
            for c in out["codes"]:
                print(c)
            print(_json.dumps({k: out[k] for k in ("batch", "plan_id", "count")}, ensure_ascii=False, indent=2))
        elif args.action == "cards-list":
            redeemed = None if args.redeemed is None else (str(args.redeemed).lower() in ("1", "true", "yes"))
            print(_json.dumps(store.list_cards(batch=args.batch, redeemed=redeemed), ensure_ascii=False, indent=2))
        elif args.action == "redeem":
            res = store.redeem_card(args.code or "", args.tenant_id or "", tenants)
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        elif args.action == "orders":
            print(_json.dumps(store.list_orders(args.tenant_id), ensure_ascii=False, indent=2))
        elif args.action == "order-create":
            o = store.create_order(args.tenant_id or "", args.plan or "", amount_cents=args.amount_cents, note=args.note)
            print(_json.dumps(o, ensure_ascii=False, indent=2))
        elif args.action == "order-pay":
            res = store.pay_order(args.order or "", tenants, external_ref=args.external_ref)
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        elif args.action == "order-refund":
            res = store.refund_order(args.order or "", tenants, reason=getattr(args, "reason", None))
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        elif args.action == "order-cancel":
            res = store.cancel_order(args.order or "")
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        elif args.action == "ledger":
            print(_json.dumps(store.list_ledger(args.tenant_id), ensure_ascii=False, indent=2))
        else:
            return 2
        return 0
    except (BillingError, TenantError) as exc:
        print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    finally:
        store.close()
        tenants.close()


def cmd_audit(args: argparse.Namespace, cfg: Config) -> int:
    """审计日志（本地 SQLite）：list 查询 / archive 归档+签名 / alerts-check 告警评估。"""
    import json as _json

    from services.audit.store import AuditStore

    db = Path(args.db) if getattr(args, "db", None) else cfg.data_root / "audit.db"
    store = AuditStore(db)
    try:
        if args.action == "list":
            events = store.query(service=args.service, actor_type=args.actor_type, actor_id=args.actor_id,
                                 action=args.action_name, target_id=args.target_id, result=args.result,
                                 since=args.since, until=args.until, limit=args.limit, offset=args.offset)
            total = store.count(service=args.service, actor_type=args.actor_type, actor_id=args.actor_id,
                                action=args.action_name, target_id=args.target_id, result=args.result)
            print(_json.dumps({"total": total, "events": events}, ensure_ascii=False, indent=2))
        elif args.action == "archive":
            import os
            import time as _time

            from services.audit.archive import ArchiveError, export_archive

            before = args.before_ts if args.before_ts is not None else (
                _time.time() - float(args.before_days) * 86400 if args.before_days is not None else None)
            if before is None:
                print("archive 需要 --before-days 或 --before-ts", file=sys.stderr)
                return 2
            secret = args.hmac_secret or os.environ.get("PHONECTL_AUDIT_ARCHIVE_HMAC_SECRET") or None
            key = args.sign_key or os.environ.get("PHONECTL_AUDIT_SIGN_KEY_PATH") or None
            out_dir = args.out_dir or str(db.parent / "audit-archives")
            try:
                res = export_archive(store, before, out_dir, hmac_secret=secret, sign_key_path=key,
                                     key_id=args.key_id or "", prune=bool(args.prune))
            except ArchiveError as exc:
                print(f"{exc.code}: {exc.message}", file=sys.stderr)
                return 1
            if args.json:
                print(_json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"归档完成: {res['archive']}（{res['count']} 条，{res['bytes']} 字节，sha256={res['sha256'][:16]}…，"
                      f"签名={res['signature']['alg']}，删除={res['pruned']}）")
                print(f"manifest: {res['manifest']}")
            if res.get("truncated"):
                print("⚠ 达到单次导出上限，仍有更早事件未处理，请再次执行", file=sys.stderr)
            return 0
        elif args.action == "alerts-check":
            import os

            from services.audit.alerts import AlertRuleError, check_and_notify, load_rules

            try:
                rules = load_rules(args.rules)
            except AlertRuleError as exc:
                print(f"{exc.code}: {exc.message}", file=sys.stderr)
                return 1
            webhook = args.webhook or os.environ.get("PHONECTL_AUDIT_ALERT_WEBHOOK") or None
            res = check_and_notify(store, rules, webhook_url=webhook, record=not args.no_record)
            print(_json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res["delivery"]["failed"] == 0 else 1
        else:
            return 2
        return 0
    finally:
        store.close()


def cmd_tenant(args: argparse.Namespace, cfg: Config) -> int:
    """云控多租户管理（本地 SQLite）：create/list/update/delete/key-create/keys/revoke/verify/usage。"""
    import json as _json

    from services.cloud.tenant_store import TenantError, TenantStore

    db = Path(args.db) if getattr(args, "db", None) else cfg.data_root / "tenants.db"
    store = TenantStore(db)
    try:
        if args.action == "create":
            t = store.create_tenant(args.name or "", plan=args.plan, max_devices=args.max_devices,
                                    max_concurrency=args.max_concurrency,
                                    max_tasks_per_day=args.max_tasks_per_day)
            print(_json.dumps(t, ensure_ascii=False, indent=2))
        elif args.action == "list":
            print(_json.dumps(store.list_tenants(), ensure_ascii=False, indent=2))
        elif args.action == "update":
            t = store.update_tenant(args.tenant_id or "", plan=args.plan if args.plan != "pro" else None,
                                    max_devices=args.max_devices, max_concurrency=args.max_concurrency,
                                    max_tasks_per_day=args.max_tasks_per_day,
                                    disabled=True if args.disabled else None)
            print(_json.dumps(t, ensure_ascii=False, indent=2))
        elif args.action == "delete":
            ok = store.delete_tenant(args.tenant_id or "")
            print("deleted" if ok else "not_found")
            return 0 if ok else 1
        elif args.action == "key-create":
            scopes = [s.strip() for s in (args.scopes or "").split(",") if s.strip()]
            k = store.create_key(args.tenant_id or "", role=args.role, scopes=scopes)
            print("★ API Key 只显示这一次，请立即保存：")
            print(k["key"])
            print(_json.dumps({x: k[x] for x in ("key_id", "key_prefix", "tenant_id", "role", "scopes")},
                              ensure_ascii=False, indent=2))
        elif args.action == "keys":
            print(_json.dumps(store.list_keys(args.tenant_id or ""), ensure_ascii=False, indent=2))
        elif args.action == "revoke":
            ok = store.revoke_key(args.key or "")
            print("revoked" if ok else "not_found_or_revoked")
            return 0 if ok else 1
        elif args.action == "verify":
            info = store.verify_key(args.key or "")
            if info is None:
                print("invalid_or_revoked", file=sys.stderr)
                return 1
            print(_json.dumps(info, ensure_ascii=False, indent=2))
        elif args.action == "usage":
            if store.get_tenant(args.tenant_id or "") is None:
                print("tenant_not_found", file=sys.stderr)
                return 1
            print(_json.dumps(store.get_usage(args.tenant_id or ""), ensure_ascii=False, indent=2))
        elif args.action == "bind-device":
            res = store.bind_device(args.tenant_id or "", args.device or "")
            print(_json.dumps({"binding": res, "devices": store.list_tenant_devices(args.tenant_id or "")},
                              ensure_ascii=False, indent=2))
        elif args.action == "unbind-device":
            ok = store.unbind_device(args.tenant_id or "", args.device or "")
            print("unbound" if ok else "not_found")
            return 0 if ok else 1
        elif args.action == "devices":
            if store.get_tenant(args.tenant_id or "") is None:
                print("tenant_not_found", file=sys.stderr)
                return 1
            print(_json.dumps({"tenant_id": args.tenant_id, "devices": store.list_tenant_devices(args.tenant_id or "")},
                              ensure_ascii=False, indent=2))
        elif args.action == "bind-remote":
            res = store.bind_remote_agent(args.tenant_id or "", args.agent or "")
            print(_json.dumps({"binding": res, "remote_agents": store.list_remote_agents(args.tenant_id or "")},
                              ensure_ascii=False, indent=2))
        elif args.action == "unbind-remote":
            ok = store.unbind_remote_agent(args.tenant_id or "", args.agent or "")
            print("unbound" if ok else "not_found")
            return 0 if ok else 1
        elif args.action == "remote-agents":
            if store.get_tenant(args.tenant_id or "") is None:
                print("tenant_not_found", file=sys.stderr)
                return 1
            print(_json.dumps({"tenant_id": args.tenant_id,
                               "remote_agents": store.list_remote_agents(args.tenant_id or "")},
                              ensure_ascii=False, indent=2))
        elif args.action == "set-remote-methods":
            raw = getattr(args, "methods", None)
            methods = None if raw in (None, "", "default") else [s.strip() for s in str(raw).split(",") if s.strip()]
            t = store.update_tenant(args.tenant_id or "", remote_methods=methods)
            print(_json.dumps({"tenant_id": t["id"], "remote_methods": t.get("remote_methods")},
                              ensure_ascii=False, indent=2))
        else:
            return 2
        return 0
    except TenantError as exc:
        print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    finally:
        store.close()


def cmd_proxy(args: argparse.Namespace, cfg: Config) -> int:
    """IP 代理池：list / check / select（配置来自 PHONECTL_PROXIES）。"""
    from services.network.proxy_pool import ProxyPool, ProxyPoolError

    try:
        pool = ProxyPool.from_env()
    except ProxyPoolError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    if args.action == "list":
        rows = pool.list()
        for r in rows:
            lat = f"{r['latency_ms']}ms" if r["latency_ms"] is not None else "-"
            print(f"{r['url']}\thealthy={r['healthy']}\tlatency={lat}\texit_ip={r['exit_ip'] or '-'}\tfailures={r['failures']}")
        return 0
    if args.action == "check":
        results = pool.check_all()
        for r in results:
            if r["ok"]:
                print(f"✔ {r['url']}\texit_ip={r['exit_ip']}\t{r['latency_ms']}ms")
            else:
                print(f"✘ {r['url']}\t{r['error']}")
        return 0 if any(r["ok"] for r in results) else 1
    if args.action == "select":
        try:
            url = pool.select(getattr(args, "device", None))
        except ProxyPoolError as exc:
            print(f"✘ {exc}", file=sys.stderr)
            return 1
        print(url)
        return 0
    return 2


def cmd_license(args: argparse.Namespace, cfg: Config) -> int:
    """离线 License 密钥/签发/校验工具（Ed25519，配合 services/licensing 使用）。"""
    import os

    from services.licensing.license import (
        LicenseError,
        decode_license,
        generate_keypair,
        issue_license,
        verify_license,
    )

    try:
        if args.action == "keygen":
            out_dir = Path(args.out_dir).expanduser()
            out_dir.mkdir(parents=True, exist_ok=True)
            priv, pub = generate_keypair()
            priv_p = out_dir / "license-private.pem"
            pub_p = out_dir / "license-public.pem"
            priv_p.write_text(priv, encoding="utf-8")
            os.chmod(priv_p, 0o600)
            pub_p.write_text(pub, encoding="utf-8")
            print(f"✔ 已生成 Ed25519 密钥对：{priv_p}（0600）、{pub_p}")
            return 0
        if args.action == "issue":
            priv_p = Path(args.key).expanduser()
            if not priv_p.is_file():
                print(f"✘ 私钥不存在: {priv_p}", file=sys.stderr)
                return 2
            priv = priv_p.read_text(encoding="utf-8")
            feats = [x.strip() for x in (args.features or "").split(",") if x.strip()]
            token = issue_license(
                priv, device_code=args.device_code, plan=args.plan, features=feats,
                days=None if args.expires_at else args.days,
                expires_at=args.expires_at, max_concurrency=args.max_concurrency,
                max_devices=args.max_devices,
            )
            print(token)
            return 0
        if args.action == "verify":
            pub_p = Path(args.pub).expanduser()
            if not pub_p.is_file():
                print(f"✘ 公钥不存在: {pub_p}", file=sys.stderr)
                return 2
            payload = verify_license(args.token, pub_p.read_text(encoding="utf-8"),
                                     device_code=args.device_code)
            print("✔ 有效")
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.action == "inspect":
            print(json.dumps(decode_license(args.token), ensure_ascii=False, indent=2))
            return 0
    except LicenseError as exc:
        print(f"✘ {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"✘ {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 2


def cmd_repair(args: argparse.Namespace, cfg: Config) -> int:
    state = _make_state(cfg)
    state.refresh_devices()
    try:
        ok = state.repair(args.device, rebuild=bool(getattr(args, "rebuild", False)))
    except RuntimeError as exc:
        raise SystemExit(f"✘ {exc}")
    if ok:
        state.refresh_devices()
        print("✔ WDA 已修复（设备状态已刷新）")
        return 0
    print("✘ 修复仍失败：先看 repair.log / iPhone Use 日志，或跑 phonectl repair --rebuild", file=sys.stderr)
    return 1


def cmd_remote_connect(args: argparse.Namespace, cfg: Config) -> int:
    import asyncio

    from phonectl.remote.agent import RemoteAgent
    from phonectl.server.security import ensure_token

    token = args.token or ensure_token(cfg)
    state = _make_state(cfg)
    agent = RemoteAgent(state, args.server, token, name=args.name, agent_id=args.agent_id)
    print(f"phone-ctl 远程 agent 启动：{args.server}  name={agent.name}  agent_id={agent.agent_id}")
    try:
        asyncio.run(agent.run_forever())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_flow_gen(args: argparse.Namespace, cfg: Config) -> int:
    from phonectl.ai.llm import LlmClient, LlmConfig, LlmError
    from phonectl.ai.nl2flow import NL2FlowError, generate_flow

    variables = _parse_vars(args.var)
    try:
        client = LlmClient(LlmConfig.from_env())
        out = generate_flow(args.text, client, name=args.name, extra_vars=variables)
    except (LlmError, NL2FlowError) as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    flow_dict = out["dict"]
    print(json.dumps(flow_dict, ensure_ascii=False, indent=2))
    if args.refine:
        try:
            out2 = generate_flow(args.refine, client, name=args.name,
                                 extra_vars=variables, history=flow_dict["steps"])
            flow_dict = out2["dict"]
            print("— 细化后 —")
            print(json.dumps(flow_dict, ensure_ascii=False, indent=2))
        except (LlmError, NL2FlowError) as exc:
            print(f"✘ 细化失败: {exc}", file=sys.stderr)
            return 2
    if args.save:
        path = cfg.profiles_dir / "ai-flows.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                existing = {}
        existing[flow_dict["name"]] = {k: v for k, v in flow_dict.items() if k != "name"}
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已保存到 {path}（流程名 {flow_dict['name']}）")
    return 0


def cmd_ask(args, cfg) -> int:
    """自然语言目标直接驱动手机（Agent 工具循环；支持多设备选择器与 dry-run）。"""
    from phonectl.ai.agent import PROMPT_TEMPLATES, run_agent
    from phonectl.ai.llm import LlmClient, LlmConfig, LlmError
    from phonectl.ai.selectors import SelectorError, resolve_devices
    from phonectl.service import AppState

    state = AppState(cfg)
    state.refresh_devices()
    try:
        client = LlmClient(LlmConfig.from_env())
        did = state.device_id(args.device)
    except (LlmError, RuntimeError) as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    goal = (args.goal or "").strip()
    if getattr(args, "template", None):
        if args.template not in PROMPT_TEMPLATES:
            print(f"✘ 未知模板 {args.template}（可用: {', '.join(PROMPT_TEMPLATES)}）", file=sys.stderr)
            return 2
        if not goal:
            goal = PROMPT_TEMPLATES[args.template]
    if not goal:
        print("✘ 需要 goal 或 --template", file=sys.stderr)
        return 2
    selector: object = None
    if getattr(args, "all_devices", False):
        selector = "all"
    elif getattr(args, "group", None):
        selector = f"group:{args.group}"
    elif getattr(args, "devices", None):
        selector = args.devices
    try:
        target_ids = resolve_devices(state, selector, default_ids=[did],
                                     max_devices=int(getattr(args, "max_devices", 8)))
    except SelectorError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    if getattr(args, "dry_run", False):
        print(f"[dry-run] 目标设备 {target_ids}（只规划不执行写操作）")

    def on_event(ev: dict) -> None:
        t = ev.get("type")
        if t == "assistant" and ev.get("content"):
            print(f"🤖 {ev['content']}")
        elif t == "tool":
            mark = "✔" if ev.get("ok") else "✘"
            a = json.dumps(ev.get("args"), ensure_ascii=False)
            print(f"{mark} {ev.get('name')} {a[:120]}")
        elif t == "ask_human":
            print(f"🙋 {ev.get('reason')}")
        elif t == "error":
            print(f"✘ {ev.get('reason')}")

    res = run_agent(state, target_ids[0], goal, client, max_steps=args.max_steps, on_event=on_event,
                    targets=target_ids, dry_run=bool(getattr(args, "dry_run", False)),
                    max_devices=int(getattr(args, "max_devices", 8)),
                    max_tokens=int(getattr(args, "max_tokens", 0)))
    if res.get("answer"):
        print(f"答案：{res['answer']}")
    elif res.get("reason"):
        print(f"未完成：{res['reason']}")
    print(f"报告：{res.get('report')}")
    return 0 if res.get("ok") else 1


def cmd_js(args: argparse.Namespace, cfg: Config) -> int:
    """通过本机控制面 HTTP 下发 JS 脚本到 Android Agent（需先 `phonectl serve`）。"""
    import urllib.error
    import urllib.request
    from phonectl.server.security import ensure_token

    token = ensure_token(cfg)
    base = f"http://{cfg.host}:{cfg.http_port}"

    def http(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 60) -> Any:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(base + path, data=data, method=method, headers={
            "X-PhoneCtl-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="ignore")
            raise SystemExit(f"✘ HTTP {exc.code}: {body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise SystemExit(f"✘ 无法连接控制面 {base}（先运行 phonectl serve）: {exc.reason}") from exc

    agent_id = args.agent
    if not agent_id:
        agents = http("GET", "/agents").get("agents", [])
        if not agents:
            raise SystemExit("没有在线 Agent")
        agent_id = agents[0]["agent_id"]
    source = args.source
    if args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            source = fh.read()
    if source is None and not args.script_id:
        if sys.stdin.isatty():
            raise SystemExit("需要 --file / --source / --script-id，或从 stdin 传入脚本")
        source = sys.stdin.read()
    params = json.loads(args.params) if args.params else None
    body: dict[str, Any] = {"params": params, "wait_s": args.wait_s, "timeout_ms": args.timeout_ms}
    if getattr(args, "encrypt", False):
        body["encrypt"] = True
    if source is not None:
        body["source"] = source
    if args.script_id:
        body["script_id"] = args.script_id
    res = http("POST", f"/agents/{agent_id}/scripts/run", body, timeout=args.wait_s + 30)
    for line in res.get("logs") or []:
        print(f"[log] {line}")
    print(f"state={res.get('state')}  duration_ms={res.get('duration_ms')}")
    if res.get("error"):
        print(f"error: {res['error']}")
    if res.get("result") is not None:
        val = res["result"]
        print("result:", val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
    return 0 if res.get("state") == "finished" else 1


def cmd_hid(args: argparse.Namespace, cfg: Config) -> int:
    """iOS HID/BLE 板卡设备（无 WDA）：status / calib / test。"""
    import json as _json

    from phonectl.devices.drivers.base import DriverError
    from phonectl.devices.hid_calibration import CalibrationStore, HidCalibration
    from phonectl.devices.hid_factory import build_hid_driver, parse_hid_devices
    from phonectl.devices.hid_transport import SerialHidTransport

    sub = getattr(args, "hid_cmd", None)
    store = CalibrationStore(Path(cfg.data_root) / "hid")
    if sub == "calib":
        did = str(args.device_id or "").strip()
        if not did:
            print("✘ 需要 --device <udid>", file=sys.stderr)
            return 2
        try:
            import dataclasses as _dc

            from phonectl.devices.hid_pointer import fit_linear

            samples: list[tuple[float, float, float, float]] = []
            if getattr(args, "samples", None):
                raw_samples = Path(args.samples).expanduser().read_text(encoding="utf-8")
                data_s = _json.loads(raw_samples)
                if not isinstance(data_s, list):
                    raise ValueError("--samples 文件必须是数组")
                for item in data_s:
                    if isinstance(item, dict):
                        vals = (item.get("target_x"), item.get("target_y"),
                                item.get("observed_x"), item.get("observed_y"))
                    elif isinstance(item, (list, tuple)) and len(item) == 4:
                        vals = tuple(item)
                    else:
                        raise ValueError("样本格式应为 [target_x,target_y,observed_x,observed_y]")
                    samples.append(tuple(float(v) for v in vals))  # type: ignore[arg-type]
            if getattr(args, "interactive", False):
                print("交互校准：输入 target_x,target_y,observed_x,observed_y（归一化 0..1，空行结束）",
                      file=sys.stderr)
                while True:
                    try:
                        print("样本> ", end="", file=sys.stderr, flush=True)
                        line = input().strip()
                    except EOFError:
                        break
                    if not line:
                        break
                    parts = [x.strip() for x in line.replace("，", ",").split(",")]
                    if len(parts) != 4:
                        print("✘ 需要 4 个数值：target_x,target_y,observed_x,observed_y", file=sys.stderr)
                        continue
                    vals = [float(x) for x in parts]
                    if any(v < 0 or v > 1 for v in vals):
                        print("✘ 归一化坐标必须在 0..1", file=sys.stderr)
                        continue
                    samples.append((vals[0], vals[1], vals[2], vals[3]))
            if samples:
                cal = fit_linear(samples, int(args.screen_w), int(args.screen_h))
                cal = _dc.replace(cal, pointer_settle_ms=int(args.pointer_settle_ms),
                                  click_settle_ms=int(args.click_settle_ms),
                                  rotation=int(args.rotation))
            else:
                cal = HidCalibration(
                    screen_w=int(args.screen_w), screen_h=int(args.screen_h),
                    offset_x=float(args.offset_x), offset_y=float(args.offset_y),
                    scale_x=float(args.scale_x), scale_y=float(args.scale_y),
                    pointer_settle_ms=int(args.pointer_settle_ms),
                    click_settle_ms=int(args.click_settle_ms), rotation=int(args.rotation))
            p = store.save(did, cal)
        except (DriverError, ValueError, OSError) as exc:
            print(f"✘ HID 校准保存失败: {exc}", file=sys.stderr)
            return 2
        if getattr(args, "json", False):
            print(_json.dumps({"ok": True, "path": str(p), "calibration": cal.to_dict()}, ensure_ascii=False))
        else:
            print(f"✔ HID 校准已保存: {p}（screen={cal.screen_w}x{cal.screen_h} "
                  f"scale=({cal.scale_x},{cal.scale_y}) offset=({cal.offset_x},{cal.offset_y})）")
        return 0
    try:
        entries = parse_hid_devices(os.environ.get("PHONECTL_HID_DEVICES", ""))
    except DriverError as exc:
        print(f"✘ {exc}", file=sys.stderr)
        return 2
    if sub == "status":
        if not entries:
            print("未配置 PHONECTL_HID_DEVICES（HID 功能关闭）")
            return 0
        rows = []
        all_ok = True
        for did, entry in entries.items():
            tr = SerialHidTransport(entry["port"])
            try:
                st = tr.call({"cmd": "status"}, timeout=float(args.timeout))
            finally:
                tr.close()
            cal = None
            try:
                cal = store.load(did)
            except DriverError:
                cal = None
            ok = bool(isinstance(st, dict) and st.get("ok"))
            all_ok = all_ok and ok
            rows.append({"id": did, "name": entry["name"], "port": entry["port"], "ok": ok,
                         "status": st, "calibrated": cal is not None,
                         "screen": [cal.screen_w, cal.screen_h] if cal else None})
        if getattr(args, "json", False):
            print(_json.dumps({"ok": all_ok, "devices": rows}, ensure_ascii=False, indent=2))
        else:
            for r in rows:
                mark = "✔" if r["ok"] else "✘"
                if r["ok"]:
                    extra = (f"firmware={r['status'].get('firmware')} "
                             f"mode={r['status'].get('mode', '-')} pointer={r['status'].get('pointer', '-')}")
                else:
                    extra = f"err={r['status'].get('error')}"
                print(f"{mark} {r['id']} {r['name']} port={r['port'] or '-'} {extra} "
                      f"calibrated={'yes' if r['calibrated'] else 'no'}")
        return 0 if all_ok else 1
    if sub == "doctor":
        from phonectl.devices.hid_doctor import run_doctor

        report = run_doctor(cfg, device_id=str(getattr(args, "device_id", None) or "") or None)
        if getattr(args, "json", False):
            print(_json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(("✔" if report.get("ok") else "✘") + f" HID doctor: {report.get('summary')}")
            for item in report.get("devices", []):
                print(f"  {item['id']}: {'ok' if item['ok'] else 'FAIL'}")
                for chk in item.get("checks", []):
                    print(f"    {'✔' if chk['ok'] else '✘'} {chk['name']}: {chk.get('detail', '')}")
        return 0 if report.get("ok") else 1
    if sub == "test":
        try:
            drv = build_hid_driver(cfg)
        except DriverError as exc:
            print(f"✘ {exc}", file=sys.stderr)
            return 2
        if drv is None:
            print("✘ 未配置 PHONECTL_HID_DEVICES", file=sys.stderr)
            return 2
        did = str(getattr(args, "device_id", None) or "").strip()
        devices = drv.list_devices()
        if not did:
            did = devices[0].id if devices else ""
        if not did or did not in {d.id for d in devices}:
            print(f"✘ HID 设备不存在: {did or '(空)'}", file=sys.stderr)
            return 2
        out: dict[str, Any] = {"ok": True, "device_id": did, "steps": []}
        try:
            tr = drv._transport(did)
            st = tr.call({"cmd": "status"})
            out["steps"].append({"step": "status", "res": st})
            if not (isinstance(st, dict) and st.get("ok")):
                out["ok"] = False
            if getattr(args, "tap", None):
                xs = str(args.tap).split(",")
                if len(xs) != 2:
                    print("✘ --tap 需要 x,y（归一化 0..1 或配合 --pixel）", file=sys.stderr)
                    return 2
                x, y = float(xs[0]), float(xs[1])
                drv.tap(did, x, y, norm=not bool(args.pixel))
                out["steps"].append({"step": "tap", "x": x, "y": y, "norm": not bool(args.pixel)})
            if getattr(args, "shot", None):
                raw = drv.screenshot_jpeg(did, quality=80)
                outp = Path(args.shot).expanduser()
                outp.parent.mkdir(parents=True, exist_ok=True)
                outp.write_bytes(raw)
                out["steps"].append({"step": "screenshot", "path": str(outp), "bytes": len(raw)})
        except DriverError as exc:
            out["ok"] = False
            out["error"] = str(exc)
        if getattr(args, "json", False):
            print(_json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(("✔" if out["ok"] else "✘") + f" HID test {did}" + (f": {out.get('error')}" if out.get("error") else ""))
        return 0 if out["ok"] else 1
    print("用法: phonectl hid status [--json] | phonectl hid calib --device ID [--screen-w ...] | "
          "phonectl hid doctor [--device ID] | phonectl hid test [--device ID] [--tap x,y] [--shot out.jpg]", file=sys.stderr)
    return 2


def cmd_agent_web(args: argparse.Namespace, cfg: Config) -> int:
    """Agent 会话页（DSH Web，8830）：起 phone-ctl MCP + dsh web，入口写 <data_root>/chat/agent-url.txt。"""
    from phonectl import agent_web

    try:
        return agent_web.run(cfg, port=getattr(args, "port", None) or None,
                             with_mcp=not getattr(args, "no_mcp", False))
    except agent_web.AgentWebError as exc:
        print(f"✘ agent-web: {exc}", file=sys.stderr)
        return 2


def cmd_pmd3(args: argparse.Namespace, cfg: Config) -> int:
    """内置 pymobiledevice3 CLI 代理（供冻结态 subprocess 调用）：`phonectl pmd3 -- <pymobiledevice3 args>`。"""
    import runpy

    argv = [a for a in list(getattr(args, "args", []) or [])]
    while argv and argv[0] == "--":
        argv = argv[1:]
    old_argv = sys.argv
    sys.argv = ["pymobiledevice3", *argv]
    try:
        runpy.run_module("pymobiledevice3", run_name="__main__", alter_sys=True)
        return 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 1
    except ModuleNotFoundError as exc:
        print(f"✘ 缺少 pymobiledevice3（源码模式：pip install '.[ios-hid]'）: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"✘ pmd3: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        sys.argv = old_argv


def cmd_run_py(args: argparse.Namespace, cfg: Config) -> int:
    """用内置 Python 运行时执行一个纯 Python 脚本（冻结态给 iPhone-use MCP server 等用）。"""
    import runpy

    target = Path(getattr(args, "script", "") or "").expanduser()
    if not target.is_file():
        print(f"✘ 脚本不存在: {target}", file=sys.stderr)
        return 2
    rest = [a for a in list(getattr(args, "args", []) or [])]
    while rest and rest[0] == "--":
        rest = rest[1:]
    old_argv = sys.argv
    sys.argv = [str(target), *rest]
    added = False
    if str(target.parent) not in sys.path:
        sys.path.insert(0, str(target.parent))
        added = True
    try:
        runpy.run_path(str(target), run_name="__main__")
        return 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 1
    except Exception as exc:  # noqa: BLE001
        print(f"✘ run-py: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    finally:
        sys.argv = old_argv
        if added and sys.path and sys.path[0] == str(target.parent):
            sys.path.pop(0)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="phonectl", description="手机自动化：驱动 + 感知 + 流程 + MCP")
    p.add_argument("--device", default=None, help="设备 id（默认第一台已连接真机）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("devices", help="列出设备")
    sp.set_defaults(func=cmd_devices)

    sp = sub.add_parser("observe", help="读当前屏幕（节点树 + 文本 + 截图）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_observe)

    sp = sub.add_parser("find", help="定位元素（默认自动降级链）")
    sp.add_argument("target")
    sp.add_argument("--by", default="auto", help="auto|tree|ocr|template|vlm")
    sp.set_defaults(func=cmd_find)

    sp = sub.add_parser("tap-text", help="按文字点按（先定位，定位失败不点）")
    sp.add_argument("target")
    sp.add_argument("--by", default="auto")
    sp.set_defaults(func=cmd_tap_text)

    sp = sub.add_parser("flows", help="列出流程文件里的流程")
    sp.add_argument("--flows", default=None)
    sp.set_defaults(func=cmd_flows)

    sp = sub.add_parser("flow-js", help="流程/录制结果 → 主机侧 JS 脚本（phonectl host-js 可直接运行）")
    sp.add_argument("--flow", required=True, help="流程名（flows 文件里的 key）")
    sp.add_argument("--flows", default=None, help="flows JSON 文件（默认 profiles/flows.json）")
    sp.add_argument("--out", default=None, help="写入 JS 文件（默认打印到 stdout）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_flow_js)

    sp = sub.add_parser("subcontrol", help="主控-分控桥（分控侧注册并周期上报本机设备池到主控）")
    sp.set_defaults(func=cmd_subcontrol)
    subsc = sp.add_subparsers(dest="subcontrol_cmd")
    scr = subsc.add_parser("run", help="注册/心跳到主控（首次需 --master-token/--name；之后用 state 文件里的 id/secret）")
    scr.add_argument("--master-url", default=None, help="主控地址（如 http://10.0.0.5:8840；或用 PHONECTL_SUBCONTROL_MASTER_URL）")
    scr.add_argument("--master-token", default=None, help="主控 master token（仅注册/轮换时用；或用 PHONECTL_SUBCONTROL_MASTER_TOKEN）")
    scr.add_argument("--name", default=None, help="分控节点名（默认 主机名-subcontrol）")
    scr.add_argument("--url", default=None, help="本机控制面地址（默认 http://127.0.0.1:8840）")
    scr.add_argument("--local-token", default=None, help="本机控制面 token（默认 env PHONECTL_TOKEN）")
    scr.add_argument("--state-file", default=None, help="保存 id/secret 的 state 文件（默认 data_root/subcontrol-client.json）")
    scr.add_argument("--interval", type=float, default=15.0, help="心跳间隔秒（默认 15）")
    scr.add_argument("--timeout", type=float, default=5.0, help="HTTP 超时秒（默认 5）")
    scr.add_argument("--once", action="store_true", help="注册/心跳一次就退出")
    scr.add_argument("--json", action="store_true")
    scr.set_defaults(func=cmd_subcontrol)
    scc = subsc.add_parser("call", help="经主控把设备动作转发到分控（observe/screenshot/tap/tap_text/swipe/type/repair）")
    scc.add_argument("--master-url", default=None)
    scc.add_argument("--master-token", default=None)
    scc.add_argument("--id", required=True, dest="subcontrol_id", help="分控 id")
    scc.add_argument("--device", required=True, help="分控侧设备 id")
    scc.add_argument("--action", required=True)
    scc.add_argument("--params", default=None, help="JSON 对象（如 curve 花括号: {\"x\":0.5,\"y\":0.5}）")
    scc.add_argument("--timeout", type=float, default=30.0)
    scc.add_argument("--json", action="store_true")
    scc.set_defaults(func=cmd_subcontrol)
    scb = subsc.add_parser("batch", help="经主控向分控批量转发设备动作（白名单动作 fanout）")
    scb.add_argument("--master-url", default=None)
    scb.add_argument("--master-token", default=None)
    scb.add_argument("--id", required=True, dest="subcontrol_id")
    scb.add_argument("--devices", default=None, help="设备 id 逗号分隔")
    scb.add_argument("--action", required=True)
    scb.add_argument("--params", default=None, help="JSON 对象")
    scb.add_argument("--jitter-ms", type=int, default=0)
    scb.add_argument("--max-workers", type=int, default=4)
    scb.add_argument("--timeout", type=float, default=30.0)
    scb.add_argument("--json", action="store_true")
    scb.set_defaults(func=cmd_subcontrol)
    scp = subsc.add_parser("push-flow", help="把 flow JSON 下发到分控 /flows/save")
    scp.add_argument("--master-url", default=None)
    scp.add_argument("--master-token", default=None)
    scp.add_argument("--id", required=True, dest="subcontrol_id")
    scp.add_argument("--file", required=True, help="单个 flow JSON 文件")
    scp.add_argument("--name", default=None, help="流程名（默认取文件 name）")
    scp.add_argument("--timeout", type=float, default=30.0)
    scp.add_argument("--json", action="store_true")
    scp.set_defaults(func=cmd_subcontrol)
    scf = subsc.add_parser("flow-run", help="在分控按 device_ids 批量运行已下发流程")
    scf.add_argument("--master-url", default=None)
    scf.add_argument("--master-token", default=None)
    scf.add_argument("--id", required=True, dest="subcontrol_id")
    scf.add_argument("--flow", required=True)
    scf.add_argument("--devices", default=None, help="设备 id 逗号分隔")
    scf.add_argument("--var", action="append", default=[], help="key=value，可多次")
    scf.add_argument("--jitter-ms", type=int, default=800)
    scf.add_argument("--max-workers", type=int, default=4)
    scf.add_argument("--timeout", type=float, default=40.0)
    scf.add_argument("--json", action="store_true")
    scf.set_defaults(func=cmd_subcontrol)

    sp = sub.add_parser("db", help="数据库工具（SQLite → PostgreSQL 一次性迁移）")
    sp.set_defaults(func=cmd_db_migrate)
    db_sub = sp.add_subparsers(dest="db_cmd")
    dbm = db_sub.add_parser("migrate", help="把 SQLite 库迁移到 Postgres（建表+搬数据+行数/摘要校验）")
    dbm.add_argument("--sqlite", required=True, help="源 SQLite 文件")
    dbm.add_argument("--postgres", default=None, help="目标 DSN（postgresql://user:pass@host:port/db）或 env PHONECTL_POSTGRES_DSN")
    dbm.add_argument("--schema", default="public", help="目标 schema（默认 public；不存在会创建）")
    dbm.add_argument("--tables", default=None, help="只迁移这些表（逗号分隔；默认全部非 sqlite_ 表）")
    dbm.add_argument("--if-exists", dest="if_exists", default="fail", choices=["fail", "skip", "drop"], help="目标表已存在时的处理（默认 fail）")
    dbm.add_argument("--batch-size", type=int, default=500)
    dbm.add_argument("--dry-run", action="store_true", help="只打印 DDL/行数，不连接 Postgres")
    dbm.add_argument("--no-verify", action="store_true", help="跳过行数/摘要校验")
    dbm.add_argument("--json", action="store_true")
    dbm.set_defaults(func=cmd_db_migrate)
    dbb = db_sub.add_parser("backup", help="PostgreSQL 逻辑备份（zip + manifest）")
    dbb.add_argument("--postgres", default=None, help="源 DSN（或 env PHONECTL_POSTGRES_DSN）")
    dbb.add_argument("--out", default=None, help="输出 zip（默认当前目录 phonectl-pg-backup-<ts>.zip）")
    dbb.add_argument("--schema", default="public")
    dbb.add_argument("--tables", default=None, help="只备份这些表（逗号分隔；默认全部 base table）")
    dbb.add_argument("--json", action="store_true")
    dbb.set_defaults(func=cmd_db_backup)
    dbr = db_sub.add_parser("restore", help="PostgreSQL 逻辑恢复（校验 sha256；默认仅空表可恢复）")
    dbr.add_argument("--archive", required=True, help="备份 zip 路径")
    dbr.add_argument("--postgres", default=None, help="目标 DSN（或 env PHONECTL_POSTGRES_DSN）")
    dbr.add_argument("--schema", default=None, help="目标 schema（默认用备份 manifest 的）")
    dbr.add_argument("--force", action="store_true", help="目标表非空时 TRUNCATE CASCADE 后导入")
    dbr.add_argument("--json", action="store_true")
    dbr.set_defaults(func=cmd_db_restore)
    dbd = db_sub.add_parser("migrate-dir", help="批量把目录下 SQLite 文件迁移到同一 Postgres schema")
    dbd.add_argument("--sqlite-dir", required=True, help="SQLite 文件所在目录")
    dbd.add_argument("--postgres", default=None, help="目标 DSN（或 env PHONECTL_POSTGRES_DSN）")
    dbd.add_argument("--schema", default="public")
    dbd.add_argument("--pattern", default="*.db", help="文件匹配 glob（默认 *.db）")
    dbd.add_argument("--if-exists", dest="if_exists", default="fail", choices=["fail", "skip", "drop"])
    dbd.add_argument("--batch-size", type=int, default=500)
    dbd.add_argument("--dry-run", action="store_true")
    dbd.add_argument("--no-verify", action="store_true")
    dbd.add_argument("--json", action="store_true")
    dbd.set_defaults(func=cmd_db_migrate_dir)

    sp = sub.add_parser("run", help="跑一条流程并落证据")
    sp.add_argument("--flow", required=True)
    sp.add_argument("--flows", default=None)
    sp.add_argument("--var", action="append", default=[], help="key=value，可多次")
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("diff", help="对比两次 run")
    sp.add_argument("run_a")
    sp.add_argument("run_b")
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("backup", help="备份数据目录（SQLite 一致性快照 + JSON 配置，zip + manifest）")
    sp.add_argument("--data-dir", default=None, help="数据目录（默认 data_root）")
    sp.add_argument("--out", default=None, help="输出 zip 路径（默认 data_root/backups/...）")
    sp.add_argument("--include-token", action="store_true", help="包含 token 文件（默认不含）")
    sp.add_argument("--include-runs", action="store_true", help="包含 runs 目录（可能很大）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("restore", help="从备份 zip 恢复数据目录（校验 manifest/路径/sha256；冲突需 --force）")
    sp.add_argument("archive")
    sp.add_argument("--data-dir", default=None, help="目标数据目录（默认 data_root）")
    sp.add_argument("--force", action="store_true", help="覆盖目标已有文件")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_restore)

    sp = sub.add_parser("diag", help="生成诊断包（版本/环境/DB integrity/脱敏日志）")
    sp.add_argument("--data-dir", default=None, help="数据目录（默认 data_root）")
    sp.add_argument("--out", default=None, help="输出 zip 路径（默认 data_root/diag/...）")
    sp.add_argument("--log", action="append", default=[], help="额外日志文件（可多次）")
    sp.add_argument("--probe", action="store_true", help="探测本机服务端口（8840/8850/18110/8853）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_diag)

    sp = sub.add_parser("upgrade", help="升级检查（离线 release manifest）与数据目录迁移（幂等，迁移前自动备份）")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true", help="检查是否有新版本（只读，不下载不安装）")
    g.add_argument("--migrate", action="store_true", help="迁移数据目录 SQLite 结构（默认先备份，幂等）")
    sp.add_argument("--manifest", default=None, help="release manifest 路径或 URL（默认 PHONECTL_UPDATE_MANIFEST）")
    sp.add_argument("--data-dir", default=None, help="migrate 目标数据目录（默认 data_root；未指定时同时迁移 services 缓存目录）")
    sp.add_argument("--services-dir", default="~/.cache/phonectl", help="services 库目录（默认 ~/.cache/phonectl）")
    sp.add_argument("--dry-run", action="store_true", help="migrate 只报告待迁移项，不写库也不备份")
    sp.add_argument("--no-backup", action="store_true", help="migrate 跳过迁移前备份（不推荐）")
    sp.add_argument("--postgres", default=None, help="migrate 目标 PostgreSQL DSN（或 PHONECTL_DB_BACKEND=postgres + PHONECTL_POSTGRES_DSN）")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_upgrade)

    sp = sub.add_parser("host-js", help="主机侧 JS（Node 执行，驱动本机连接的 iOS/Android/PC 设备；不需要 Agent）")
    sp.add_argument("--file", default=None, help="脚本文件路径")
    sp.add_argument("--source", default=None, help="脚本源码（也可 stdin）")
    sp.add_argument("--params", default=None, help="脚本 params JSON 对象")
    sp.add_argument("--timeout", type=float, default=60.0, help="执行超时秒（默认 60）")
    sp.add_argument("--json", action="store_true", help="JSON 输出")
    sp.set_defaults(func=cmd_host_js)

    sp = sub.add_parser("setup", help="首次启动向导：检查环境/初始化数据目录与 token（幂等）")
    sp.add_argument("--data-dir", default=None, help="数据目录（默认 ~/Library/Application Support/phone-ctl 或 PHONECTL_DATA）")
    sp.add_argument("--token", default=None, help="指定 token（默认 PHONECTL_TOKEN 或已有/自动生成）")
    sp.add_argument("--vision-url", default=None, help="视觉服务地址（如 http://127.0.0.1:8850）")
    sp.add_argument("--non-interactive", action="store_true", help="不询问，直接执行")
    sp.add_argument("--check", action="store_true", help="只检查环境，不创建/修改任何文件")
    sp.add_argument("--json", action="store_true", help="JSON 输出")
    sp.set_defaults(func=cmd_setup)

    sp = sub.add_parser("serve", help="起 HTTP 控制面（REST + SSE + 设备墙）")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("agent-web", help="Agent 会话页（DSH Web，8830）：起 MCP + dsh web（打包版点「Agent 会话」由 Electron 调它）")
    sp.add_argument("--port", type=int, default=None, help="监听端口（默认 PHONECTL_AGENT_PORT 或 8830）")
    sp.add_argument("--no-mcp", action="store_true", help="不自动起 phone-ctl MCP（8841 已在跑 / 不需要）")
    sp.set_defaults(func=cmd_agent_web)

    sp = sub.add_parser("client", help="桌面客户端：launch/status/doctor/open/stop/restart/logs/install-deps（跨平台）")
    sp.add_argument("action", nargs="?", default="launch",
                    choices=["launch", "start", "status", "doctor", "open", "stop", "restart", "logs",
                             "update", "install-deps"],
                    help="默认 launch（双击 .app 走它）")
    sp.add_argument("--url", default=None, help="控制面地址（默认 PHONECTL_URL 或 http://127.0.0.1:8840）")
    sp.add_argument("--no-browser", action="store_true", help="launch/open 只打印地址，不开浏览器")
    sp.add_argument("--lines", type=int, default=50, help="logs 显示尾部行数（默认 50）")
    sp.add_argument("--manifest", default=None, help="update：release manifest 地址（默认 PHONECTL_UPDATE_MANIFEST）")
    sp.add_argument("--check", action="store_true", help="update：只检查更新（默认行为）")
    sp.add_argument("--download", action="store_true", help="update：下载安装包并校验 sha256")
    sp.add_argument("--apply", action="store_true", help="update：安装已下载的安装包（macOS .dmg 替换 .app；Windows .zip 覆盖安装目录）")
    sp.add_argument("--dmg", default=None, help="update --apply：指定安装包路径（macOS .dmg / Windows .zip）")
    sp.add_argument("--out", default=None, help="update --download：输出目录（默认 ~/Downloads）")
    sp.add_argument("--target-dir", default=None, help="update --apply：安装到哪个目录（默认 /Applications 或 ~/Applications）")
    sp.add_argument("--force", action="store_true", help="update --apply：源码模式也允许（测试用）")
    sp.add_argument("--only", default="", help="install-deps 只装指定工具（逗号分隔：adb,ffmpeg）")
    sp.add_argument("--yes", action="store_true", help="install-deps 真的执行安装（默认只打印命令）")
    sp.add_argument("--json", action="store_true", help="JSON 输出")
    sp.set_defaults(func=cmd_client)

    sp = sub.add_parser("gateway", help="控制面 sticky 网关（多副本：Agent WS/设备 REST 固定到同一上游）")
    sp.add_argument("--upstreams", default=None, help="上游控制面地址，逗号分隔（或 PHONECTL_GATEWAY_UPSTREAMS）")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8858)
    sp.add_argument("--health-interval", type=float, default=5.0, help="上游健康检查间隔秒（默认 5）")
    sp.add_argument("--health-timeout", type=float, default=1.0, help="上游健康检查超时秒（默认 1）")
    sp.add_argument("--timeout", type=float, default=60.0, help="HTTP 请求上游超时秒（默认 60）")
    sp.add_argument("--redis-url", default=None, help="共享路由表 Redis（默认 env PHONECTL_GATEWAY_REDIS_URL/PHONECTL_REDIS_URL；不配则进程内）")
    sp.add_argument("--route-ttl", type=float, default=60.0, help="Redis 路由键 TTL 秒（默认 60）")
    sp.add_argument("--route-refresh", type=float, default=15.0, help="WS 存活期路由 TTL 刷新间隔秒（默认 15）")
    sp.set_defaults(func=cmd_gateway)

    sp = sub.add_parser("mcp", help="起 MCP server（streamable-http）")
    sp.set_defaults(func=cmd_mcp)

    sp = sub.add_parser("fanout", help="同一条流程广播到多台设备并发执行")
    sp.add_argument("--flow", default=None)
    sp.add_argument("--flow-map", default=None, help="按平台选流程，如 ios=ios-settings,android=android-settings")
    sp.add_argument("--devices", nargs="*", default=None)
    sp.add_argument("--flows", default=None)
    sp.add_argument("--var", action="append", default=[])
    sp.add_argument("--max-workers", type=int, default=4)
    sp.set_defaults(func=cmd_fanout)

    sp = sub.add_parser("schedule", help="定时任务：add / list / remove")
    sp.add_argument("action", choices=["add", "list", "remove"])
    sp.add_argument("name", nargs="?", default="")
    sp.add_argument("--flow", default="")
    sp.add_argument("--device", default=None)
    sp.add_argument("--cron", default=None)
    sp.add_argument("--interval", type=float, default=None)
    sp.add_argument("--flows", default=None)
    sp.add_argument("--var", action="append", default=[])
    sp.add_argument("--ai", action="store_true", help="添加定时 AI 任务（kind=ai）")
    sp.add_argument("--goal", default="", help="AI 目标（可配合 --template）")
    sp.add_argument("--template", default=None, help="AI 提示模板：observe_all/home_all/open_settings_all")
    sp.add_argument("--devices", default=None, help="AI 设备选择器：all / group:名 / id1,id2")
    sp.add_argument("--all", dest="all_devices", action="store_true", help="AI 作用于全部设备")
    sp.add_argument("--group", default=None, help="AI 作用于已保存分组")
    sp.add_argument("--dry-run", action="store_true", help="AI 只规划不执行写操作")
    sp.add_argument("--max-steps", dest="ai_max_steps", type=int, default=8)
    sp.add_argument("--max-tokens", type=int, default=0)
    sp.add_argument("--max-devices", type=int, default=8)
    sp.set_defaults(func=cmd_schedule)

    sp = sub.add_parser("schedule-start", help="启动调度器循环（前台）")
    sp.set_defaults(func=cmd_schedule_start)

    sp = sub.add_parser("mcp-call", help="连接第三方 MCP stdio server：列出/调用工具")
    sp.add_argument("--cmd", required=True, help='启动命令，如 "python3 server.py" 或 "npx -y pkg"')
    sp.add_argument("--list", action="store_true", help="列出工具")
    sp.add_argument("--tool", default=None, help="调用工具名")
    sp.add_argument("--args", default="{}", help="工具参数 JSON 对象")
    sp.add_argument("--timeout", type=float, default=20.0)
    sp.add_argument("--framing", choices=["newline", "lsp"], default="newline")
    sp.set_defaults(func=cmd_mcp_call)

    sp = sub.add_parser("license",
                        help="离线 License（Ed25519）：keygen / issue / verify / inspect（配合 services/licensing 使用）")
    sp.add_argument("action", choices=["keygen", "issue", "verify", "inspect"])
    sp.add_argument("--out-dir", default=".", help="keygen 输出目录")
    sp.add_argument("--key", default="license-private.pem", help="issue 用 Ed25519 私钥 PEM")
    sp.add_argument("--pub", default="license-public.pem", help="verify 用 Ed25519 公钥 PEM")
    sp.add_argument("--token", default="", help="license token")
    sp.add_argument("--device-code", default=None)
    sp.add_argument("--plan", default="pro")
    sp.add_argument("--features", default="", help="逗号分隔功能列表")
    sp.add_argument("--days", type=int, default=30)
    sp.add_argument("--expires-at", default=None, help="ISO8601 过期时间（与 --days 二选一）")
    sp.add_argument("--max-concurrency", type=int, default=1)
    sp.add_argument("--max-devices", type=int, default=1)
    sp.set_defaults(func=cmd_license)

    sp = sub.add_parser("proxy", help="IP 代理池：list / check / select（PHONECTL_PROXIES）")
    sp.add_argument("action", choices=["list", "check", "select"])
    sp.add_argument("--device", default=None, help="按设备粘性选择代理")
    sp.set_defaults(func=cmd_proxy)

    sp = sub.add_parser("tenant", help="云控多租户（SQLite）：create/list/update/delete/key-create/keys/revoke/verify/usage/bind-device/unbind-device/devices/bind-remote/unbind-remote/remote-agents/set-remote-methods")
    sp.add_argument("action", choices=["create", "list", "update", "delete", "key-create", "keys", "revoke", "verify", "usage",
                                       "bind-device", "unbind-device", "devices", "bind-remote", "unbind-remote", "remote-agents",
                                       "set-remote-methods"])
    sp.add_argument("--db", default=None, help="租户库路径（默认 data_root/tenants.db）")
    sp.add_argument("--name", default=None)
    sp.add_argument("--tenant-id", default=None)
    sp.add_argument("--plan", default="pro")
    sp.add_argument("--max-devices", type=int, default=5)
    sp.add_argument("--max-concurrency", type=int, default=1)
    sp.add_argument("--max-tasks-per-day", type=int, default=0, help="0=不限")
    sp.add_argument("--disabled", action="store_true")
    sp.add_argument("--role", default="operator", choices=["admin", "operator", "viewer"])
    sp.add_argument("--scopes", default="", help="逗号分隔，如 devices,flows,scripts,ai")
    sp.add_argument("--key", default=None, help="API Key（verify/revoke 使用 key_id）")
    sp.add_argument("--device", default=None, help="设备 id（bind-device/unbind-device）")
    sp.add_argument("--agent", default=None, help="远程 agent id（bind-remote/unbind-remote）")
    sp.add_argument("--methods", default=None, help="远程方法白名单，逗号分隔（set-remote-methods；default/空=回退服务端默认）")
    sp.set_defaults(func=cmd_tenant)

    sp = sub.add_parser("market", help="脚本市场最小闭环（SQLite）：upload/list/show/review/version/download/delete/stats + 灰度/回滚")
    sp.add_argument("action", choices=["upload", "list", "show", "review", "version", "download", "delete", "stats",
                                       "canary", "canary-review", "canary-percent", "canary-promote", "canary-abort",
                                       "rollback"])
    sp.add_argument("id", nargs="?", default=None, help="listing id（show/review/version/download/delete/灰度/回滚）")
    sp.add_argument("--db", default=None, help="市场库路径（默认 data_root/market.db）")
    sp.add_argument("--file", default=None, help="脚本文件路径（upload/version/canary）")
    sp.add_argument("--name", default=None, help="市场名称（upload）")
    sp.add_argument("--description", default="")
    sp.add_argument("--category", default="script")
    sp.add_argument("--version", default=None, help="版本号（upload 默认 1.0.0；rollback 可指定目标版本）")
    sp.add_argument("--filename", default=None, help="下载文件名（默认取 --file 文件名）")
    sp.add_argument("--price-cents", type=int, default=0)
    sp.add_argument("--author", default="")
    sp.add_argument("--status", default=None, help="list 过滤：pending/approved/rejected")
    sp.add_argument("--q", default=None, help="list 搜索关键字")
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--review-action", default=None, help="review/canary-review 动作：approve/reject")
    sp.add_argument("--reason", default="")
    sp.add_argument("--reviewer", default="admin")
    sp.add_argument("--changelog", default="")
    sp.add_argument("--percent", type=int, default=None, help="灰度比例 0..100（canary/canary-percent）")
    sp.add_argument("--out", default=None, help="download 写入文件")
    sp.add_argument("--actor", default="cli")
    sp.set_defaults(func=cmd_market)

    sp = sub.add_parser("billing", help="计费/卡密/订单/账本（SQLite）：plans/plan-set/cards-gen/cards-list/redeem/orders/order-create/order-pay/order-cancel/ledger")
    sp.add_argument("action", choices=["plans", "plan-set", "cards-gen", "cards-list", "redeem", "orders",
                                       "order-create", "order-pay", "order-refund", "order-cancel", "ledger"])
    sp.add_argument("--db", default=None, help="计费库路径（默认 data_root/billing.db）")
    sp.add_argument("--tenant-db", default=None, help="租户库路径（默认 data_root/tenants.db）")
    sp.add_argument("--plan", default=None, help="套餐 id")
    sp.add_argument("--name", default=None, help="套餐名称")
    sp.add_argument("--price-cents", type=int, default=0)
    sp.add_argument("--days", type=int, default=None, help="套餐/卡密天数（默认取套餐天数）")
    sp.add_argument("--max-devices", type=int, default=1)
    sp.add_argument("--max-concurrency", type=int, default=1)
    sp.add_argument("--max-tasks-per-day", type=int, default=0)
    sp.add_argument("--description", default="")
    sp.add_argument("--count", type=int, default=1)
    sp.add_argument("--batch", default=None)
    sp.add_argument("--redeemed", default=None, help="cards-list 过滤：true/false")
    sp.add_argument("--code", default=None, help="兑换卡密")
    sp.add_argument("--tenant-id", default=None)
    sp.add_argument("--order", default=None, help="订单 id")
    sp.add_argument("--amount-cents", type=int, default=None)
    sp.add_argument("--external-ref", default=None)
    sp.add_argument("--note", default=None)
    sp.add_argument("--reason", default=None, help="order-refund 退款原因")
    sp.set_defaults(func=cmd_billing)

    sp = sub.add_parser("audit", help="跨服务审计日志（SQLite）：list 查询 / archive 归档+签名 / alerts-check 告警评估")
    sp.add_argument("action", choices=["list", "archive", "alerts-check"])
    sp.add_argument("--db", default=None, help="审计库路径（默认 data_root/audit.db）")
    sp.add_argument("--service", default=None)
    sp.add_argument("--actor-type", default=None)
    sp.add_argument("--actor-id", default=None)
    sp.add_argument("--action", dest="action_name", default=None, help="动作，如 http.post")
    sp.add_argument("--target-id", default=None)
    sp.add_argument("--result", default=None)
    sp.add_argument("--since", type=float, default=None, help="起始 epoch 秒")
    sp.add_argument("--until", type=float, default=None)
    sp.add_argument("--limit", type=int, default=100)
    sp.add_argument("--offset", type=int, default=0)
    sp.add_argument("--before-days", type=float, default=None, help="archive：归档 N 天前的事件")
    sp.add_argument("--before-ts", type=float, default=None, help="archive：归档 ts 早于该 epoch 秒的事件")
    sp.add_argument("--out-dir", default=None, help="archive：输出目录（默认 <db 目录>/audit-archives）")
    sp.add_argument("--prune", action="store_true", help="archive：导出成功后删除已归档行")
    sp.add_argument("--hmac-secret", default=None, help="archive/verify：HMAC-SHA256 密钥（默认 PHONECTL_AUDIT_ARCHIVE_HMAC_SECRET）")
    sp.add_argument("--sign-key", default=None, help="archive：Ed25519 私钥 PEM 路径（默认 PHONECTL_AUDIT_SIGN_KEY_PATH）")
    sp.add_argument("--key-id", default=None, help="archive：签名 key_id（默认自动）")
    sp.add_argument("--rules", default=None, help="alerts-check：告警规则 JSON 文本或文件路径（默认 PHONECTL_AUDIT_ALERT_RULES）")
    sp.add_argument("--webhook", default=None, help="alerts-check：触发后 POST 的 webhook URL（默认 PHONECTL_AUDIT_ALERT_WEBHOOK）")
    sp.add_argument("--no-record", action="store_true", help="alerts-check：不写冷却状态（纯检查）")
    sp.add_argument("--json", action="store_true", help="archive：JSON 输出（list/alerts-check 恒为 JSON）")
    sp.set_defaults(func=cmd_audit)

    sp = sub.add_parser("repair", help="修复 WDA（签名过期/掉线后重启；--rebuild 重新签名构建）")
    sp.add_argument("--rebuild", action="store_true", help="强制 setup build 重新签名（Apple ID 7 天过期）")
    sp.set_defaults(func=cmd_repair)

    sp = sub.add_parser("remote-connect", help="以出站 WSS 方式接入控制面（跨机群控/云控）")
    sp.add_argument("--server", default="ws://127.0.0.1:8840/agent/ws")
    sp.add_argument("--name", default="")
    sp.add_argument("--agent-id", default=None)
    sp.add_argument("--token", default=None)
    sp.set_defaults(func=cmd_remote_connect)

    sp = sub.add_parser("flow-gen", help="自然语言生成流程（需 PHONECTL_LLM_* 环境变量）")
    sp.add_argument("text")
    sp.add_argument("--name", default="ai-flow")
    sp.add_argument("--refine", default=None, help="对生成结果追加一条修改要求")
    sp.add_argument("--var", action="append", default=[])
    sp.add_argument("--save", action="store_true", help="写入 profiles/ai-flows.json（默认只打印）")
    sp.set_defaults(func=cmd_flow_gen)

    sp = sub.add_parser("ask", help="自然语言目标直接驱动手机（Agent 工具循环，需 LLM；支持多设备/dry-run）")
    sp.add_argument("goal", nargs="?", default="")
    sp.add_argument("--max-steps", type=int, default=12)
    sp.add_argument("--devices", default=None, help="设备选择器：all / group:分组名 / id1,id2 或 JSON 选择器")
    sp.add_argument("--all", dest="all_devices", action="store_true", help="作用于全部已连接设备")
    sp.add_argument("--group", default=None, help="作用于已保存分组")
    sp.add_argument("--dry-run", action="store_true", help="只规划不执行写操作（不真实点击/输入/按键）")
    sp.add_argument("--template", default=None, help="内置提示模板：observe_all / home_all / open_settings_all")
    sp.add_argument("--max-devices", type=int, default=8)
    sp.add_argument("--max-tokens", type=int, default=0, help="token 预算（0=不限；超出后不再执行新工具调用）")
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("js", help="下发 JS 脚本到在线 Agent（需先 phonectl serve）")
    sp.add_argument("--agent", default=None, help="agent_id（默认第一个在线 Agent）")
    sp.add_argument("--file", default=None, help="脚本文件路径")
    sp.add_argument("--source", default=None, help="内联脚本源码")
    sp.add_argument("--script-id", default=None, help="已加载脚本 id（或配合 --params 覆盖参数）")
    sp.add_argument("--params", default=None, help="JSON 参数对象（javascript 内通过 params 访问）")
    sp.add_argument("--timeout-ms", type=int, default=0, help="脚本超时毫秒（0=不限时）")
    sp.add_argument("--wait-s", type=float, default=10.0, help="等待脚本完成秒数")
    sp.add_argument("--encrypt", action="store_true", help="用控制面 PHONECTL_SCRIPT_KEY 加密下发（AES-GCM）")
    sp.set_defaults(func=cmd_js)

    sp = sub.add_parser("hid", help="iOS HID/BLE 板卡（无 WDA）：状态/校准/测试")
    hsub = sp.add_subparsers(dest="hid_cmd")
    hs = hsub.add_parser("status", help="查看 PHONECTL_HID_DEVICES 配置的板卡串口/固件/校准")
    hs.add_argument("--timeout", type=float, default=2.0)
    hs.add_argument("--json", action="store_true")
    hs.set_defaults(func=cmd_hid)
    hc = hsub.add_parser("calib", help="写入/更新某设备的 HID 指针校准（线性 scale/offset）")
    hc.add_argument("--device", dest="device_id", required=True)
    hc.add_argument("--screen-w", type=int, default=1170)
    hc.add_argument("--screen-h", type=int, default=2532)
    hc.add_argument("--offset-x", type=float, default=0.0)
    hc.add_argument("--offset-y", type=float, default=0.0)
    hc.add_argument("--scale-x", type=float, default=1.0)
    hc.add_argument("--scale-y", type=float, default=1.0)
    hc.add_argument("--pointer-settle-ms", type=int, default=0)
    hc.add_argument("--click-settle-ms", type=int, default=0)
    hc.add_argument("--rotation", type=int, default=0)
    hc.add_argument("--samples", default=None, help="样本 JSON 文件：[[tx,ty,ox,oy],...] 或对象数组")
    hc.add_argument("--interactive", action="store_true", help="交互输入样本并用 fit_linear 拟合")
    hc.add_argument("--json", action="store_true")
    hc.set_defaults(func=cmd_hid)
    hd = hsub.add_parser("doctor", help="检查 HID 配置/串口/校准/采集/与 WDA 冲突")
    hd.add_argument("--device", dest="device_id", default=None)
    hd.add_argument("--json", action="store_true")
    hd.set_defaults(func=cmd_hid)
    ht = hsub.add_parser("test", help="对 HID 设备发 status / 可选 tap / screenshot")
    ht.add_argument("--device", dest="device_id", default=None)
    ht.add_argument("--tap", default=None, help="x,y（归一化 0..1，或配 --pixel）")
    ht.add_argument("--pixel", action="store_true", help="--tap 使用像素坐标")
    ht.add_argument("--shot", default=None, help="保存一张截图到路径")
    ht.add_argument("--json", action="store_true")
    ht.set_defaults(func=cmd_hid)
    sp.set_defaults(func=cmd_hid)

    sp = sub.add_parser("pmd3", help="内置 pymobiledevice3 CLI 代理（iOS CoreDevice； phonectl pmd3 -- <args>）")
    sp.add_argument("args", nargs=argparse.REMAINDER, help="pymobiledevice3 的参数（前面可加 --）")
    sp.set_defaults(func=cmd_pmd3)

    sp = sub.add_parser("run-py", help="用内置 Python 运行时执行纯 Python 脚本（冻结态给 iPhone-use MCP 等用）")
    sp.add_argument("script", help="脚本路径")
    sp.add_argument("args", nargs=argparse.REMAINDER, help="脚本参数")
    sp.set_defaults(func=cmd_run_py)

    # 允许 --device 写在子命令之后（argparse 全局参数默认只能写在子命令前面）
    for _name, subparser in sub.choices.items():
        if _name in ("pmd3", "run-py"):
            continue  # REMAINDER 参数：别再往里塞 --device
        if not any(a.dest == "device" for a in subparser._actions):
            subparser.add_argument("--device", default=argparse.SUPPRESS, help=argparse.SUPPRESS)

    return p


def main(argv: list[str] | None = None) -> int:
    from phonectl import bins

    bins.ensure_bundled_path()  # 冻结态：内置 adb/ffmpeg 进 PATH（覆盖所有 which("adb")/默认参数调用点）
    raw = list(sys.argv[1:] if argv is None else argv)
    # 冻结态兼容：包内纯 Python 脚本（如 iPhone-use 的 wda_setup.py）会用 `sys.executable` 起子进程跑另一个 .py；
    # 打包后 sys.executable 是 phonectl 本体，所以首参是 .py 文件时等價于 `phonectl run-py <script> [args...]`。
    if raw and raw[0].lower().endswith(".py") and Path(raw[0]).expanduser().is_file():
        return int(cmd_run_py(argparse.Namespace(script=raw[0], args=raw[1:]), None))  # type: ignore[arg-type]
    args = build_parser().parse_args(argv)
    cfg = default_config()
    cfg.ensure_dirs()
    return int(args.func(args, cfg))


if __name__ == "__main__":
    raise SystemExit(main())
