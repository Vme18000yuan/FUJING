#!/usr/bin/env python3
"""Linux lifecycle manager. All process identity checks precede signalling."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".fujing"
PROCESS = STATE / "process.json"
MANIFEST = STATE / "install.json"
LOG = STATE / "server.log"
VENV = STATE / "venv"


class ControlError(Exception):
    pass


@contextmanager
def locked():
    if STATE.is_symlink():
        raise ControlError(".fujing 路径不能为符号链接")
    lock = ROOT / ".fujing-control.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ControlError("另一个管理操作正在执行，请稍后重试")
        yield


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (ValueError, OSError):
        raise ControlError(f"无法读取状态文件 {path.name}，请先检查文件内容")


def write_json(path, data):
    STATE.mkdir(mode=0o700, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as stream:
        os.chmod(tmp, 0o600)
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def process_stamp(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            return None
        return fields[19]  # starttime, /proc field 22, after pid and comm
    except (FileNotFoundError, ProcessLookupError):
        return None


def owned_process(record):
    pid = record.get("pid")
    if (
        type(pid) is not int
        or pid <= 1
        or process_stamp(pid) != record.get("start_ticks")
    ):
        return False
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        cwd = Path(f"/proc/{pid}/cwd").resolve()
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        return (
            str(ROOT / "web/server.py").encode() in cmd
            and cwd == ROOT
            and f"FUJING_INSTANCE_ID={record['instance_id']}".encode() in env
        )
    except (FileNotFoundError, ProcessLookupError, PermissionError, KeyError):
        return False


def health(record):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(
            f"http://127.0.0.1:{record['port']}/healthz", timeout=1
        ) as response:
            result = json.loads(response.read(4096))
        if (
            result.get("instance_id") == record["instance_id"]
            and result.get("status") == "ready"
        ):
            return result
        return None
    except (OSError, ValueError, KeyError):
        return False


def fingerprint(paths):
    hasher = hashlib.sha256()
    for path in sorted(paths):
        hasher.update(str(path.relative_to(ROOT)).encode())
        hasher.update(path.read_bytes())
    return hasher.hexdigest()


def run(cmd):
    subprocess.run(cmd, cwd=ROOT, check=True)


def prepare():
    for tool in ("node", "npm", "uv"):
        if not shutil.which(tool):
            raise ControlError(f"缺少 {tool}，需预先安装 Node.js 22+、npm、uv")
    major = int(
        subprocess.check_output(
            ["node", "-p", "process.versions.node.split('.')[0]"], text=True
        )
    )
    if major < 22:
        raise ControlError("当前 Node.js 版本过低，需要 22 或以上")
    STATE.mkdir(mode=0o700, exist_ok=True)
    installed = read_json(MANIFEST)
    owned = set(installed.get("owned", []))
    # Persist ownership before installation so an interrupted install can be uninstalled.
    for name in ("web/node_modules", "web/dist"):
        if not (ROOT / name).exists():
            owned.add(name)
        if (ROOT / name).is_symlink():
            raise ControlError(f"{name} 是符号链接，请先使用项目内的独立目录")
    installed["owned"] = sorted(owned)
    write_json(MANIFEST, installed)

    go_files = [ROOT / "go.mod", ROOT / "go.sum", ROOT / "scripts/build-go.sh"]
    go_files += [p for d in ("internal", "cmd") for p in (ROOT / d).rglob("*.go")]
    go_build = fingerprint(go_files)
    if installed.get("go_build") != go_build or any(
        not (STATE / "bin" / n).is_file()
        for n in ("fujing-edge", "fujing-api", "fujing-sync")
    ):
        run([str(ROOT / "scripts/build-go.sh")])
        installed["go_build"] = go_build
        write_json(MANIFEST, installed)
    requirements = fingerprint([ROOT / "web/requirements.txt"])
    new_environment = not (VENV / "bin/python").exists()
    if new_environment:
        run(["uv", "venv", str(VENV), "--python", sys.executable])
    if new_environment or installed.get("requirements") != requirements:
        run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(VENV / "bin/python"),
                "-r",
                str(ROOT / "web/requirements.txt"),
            ]
        )
        installed["requirements"] = requirements
        write_json(MANIFEST, installed)
    packages = fingerprint([ROOT / "web/package.json", ROOT / "web/package-lock.json"])
    if (
        installed.get("packages") != packages
        or not (ROOT / "web/node_modules/.bin/vite").exists()
    ):
        run(["npm", "--prefix", "web", "ci", "--no-audit", "--no-fund"])
        installed["packages"] = packages
        write_json(MANIFEST, installed)
    paths = [
        ROOT / "web/index.html",
        ROOT / "web/vite.config.js",
        ROOT / "web/tsconfig.json",
        ROOT / "web/package.json",
        ROOT / "web/package-lock.json",
    ]
    paths += [
        p
        for base in ("web/src", "web/public")
        for p in (ROOT / base).rglob("*")
        if p.is_file()
    ]
    build = fingerprint(paths)
    if installed.get("build") != build or not (ROOT / "web/dist/index.html").exists():
        run(["npm", "--prefix", "web", "run", "build"])
        installed["build"] = build
        write_json(MANIFEST, installed)


def check_port(host, port):
    if not 1 <= port <= 65535:
        raise ControlError("端口必须在 1–65535 范围")
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            raise ControlError(
                f"监听地址 {host}:{port} 已被占用或不可用，未修改占用该端口的服务"
            )


def unregistered_processes(record):
    results = []
    for directory in Path("/proc").iterdir():
        if not directory.name.isdigit() or int(directory.name) == record.get("pid"):
            continue
        try:
            cmd = (directory / "cmdline").read_bytes().split(b"\0")
            if (
                str(ROOT / "web/server.py").encode() not in cmd
                and b"web/server.py" not in cmd
            ):
                continue
            if (directory / "cwd").resolve() == ROOT and process_stamp(
                int(directory.name)
            ):
                results.append(int(directory.name))
        except (OSError, ValueError):
            continue
    return results


def status(as_json=False):
    record = read_json(PROCESS)
    alive = owned_process(record)
    probe = health(record) if alive else None
    ready = bool(probe)
    unregistered = unregistered_processes(record if alive else {})
    info = dict(
        status="running"
        if ready
        else "unhealthy"
        if alive
        else "unmanaged"
        if unregistered
        else "stopped",
        pid=record.get("pid") if alive else None,
        management=f"http://127.0.0.1:{record['port']}/console/" if record else None,
        visitor=f"{record['site_host']}:{record['site_port']}" if record else None,
        log=str(LOG),
        registered=bool(record),
        components=probe.get("components", {}) if probe else {},
        unmanaged_pids=unregistered,
    )
    if as_json:
        print(json.dumps(info, ensure_ascii=False))
    elif ready:
        print(
            f"运行中 · PID {info['pid']}\n管理台 {info['management']}\n访客监听 {info['visitor']}\n日志 {LOG}"
        )
    elif alive:
        print(f"进程存在但健康检查失败 · PID {info['pid']}\n请查看日志 {LOG}")
    elif unregistered:
        print(
            f"发现未纳入管理的伏镜进程 {unregistered}，请通过其原启动入口停止后再 start"
        )
    else:
        print("已停止" + ("（登记进程已退出）" if record else ""))
    return 0 if ready else 1 if alive or unregistered else 3


def stop():
    record = read_json(PROCESS)
    if not owned_process(record):
        if unregistered_processes({}):
            raise ControlError("发现未纳入管理的本项目进程，请通过原启动入口停止")
        PROCESS.unlink(missing_ok=True)
        print("服务已停止")
        return
    os.kill(record["pid"], signal.SIGTERM)
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if not owned_process(record):
            PROCESS.unlink(missing_ok=True)
            print("已停止，实验任务与监听器已退出")
            return
        time.sleep(0.1)
    raise ControlError(
        f"进程 {record['pid']} 未在 25 秒内退出，请检查 {LOG}；状态记录已保留"
    )


def start(args):
    record = read_json(PROCESS)
    if owned_process(record):
        if health(record):
            print("服务已经运行，使用现有监听配置")
            return status()
        raise ControlError("登记进程仍在运行但未就绪，请先检查日志或停止服务")
    PROCESS.unlink(missing_ok=True)
    if unregistered_processes({}):
        raise ControlError("发现本项目已通过其他入口启动，请先停止原进程")
    for key in ("FUJING_DATA_DIR", "AGENTSHIELD_PAGES_DIR"):
        path = Path(os.getenv(key, ROOT / "web/.local")).resolve()
        if any(
            path.is_relative_to(base.resolve())
            for base in (STATE, ROOT / "web/node_modules", ROOT / "web/dist")
        ):
            raise ControlError(f"{key} 不能放在可卸载的运行组件目录中")
    port = args.port
    site_port = args.site_port if args.site_port is not None else port + 1
    if site_port == port:
        raise ControlError("管理与访客端口必须不同")
    check_port("127.0.0.1", port)
    check_port(args.site_host, site_port)
    prepare()
    instance = str(uuid4())
    env = {**os.environ, "FUJING_INSTANCE_ID": instance, "PYTHONUNBUFFERED": "1"}
    args_list = [
        str(VENV / "bin/python"),
        str(ROOT / "web/server.py"),
        "--port",
        str(port),
        "--site-port",
        str(site_port),
        "--site-host",
        args.site_host,
    ]
    logfd = os.open(LOG, os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(logfd, "ab") as log:
        process = subprocess.Popen(
            args_list,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    record = dict(
        pid=process.pid,
        start_ticks=process_stamp(process.pid),
        instance_id=instance,
        port=port,
        site_host=args.site_host,
        site_port=site_port,
        started_at=time.time(),
        runtime_dir=str(
            Path(env.get("FUJING_DATA_DIR", ROOT / "web/.local")).resolve()
        ),
        pages_dir=str(
            Path(env.get("AGENTSHIELD_PAGES_DIR", ROOT / "web/.local")).resolve()
        ),
    )
    try:
        write_json(PROCESS, record)
        installed = read_json(MANIFEST)
        installed["data_dirs"] = sorted(
            set(installed.get("data_dirs", []))
            | {record["runtime_dir"], record["pages_dir"]}
        )
        write_json(MANIFEST, installed)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise ControlError(
                    f"启动失败（退出码 {process.returncode}），请查看 {LOG}"
                )
            if health(record):
                return status()
            time.sleep(0.15)
        raise ControlError(f"启动健康检查超时，请查看 {LOG}")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                # Keep identity available for manual recovery; never silently lose a live process.
                raise ControlError(f"启动中断且进程仍存活，请执行 stop；日志 {LOG}")
        PROCESS.unlink(missing_ok=True)
        raise


def uninstall(args):
    record = read_json(PROCESS)
    if unregistered_processes(record if owned_process(record) else {}):
        raise ControlError("发现未纳入管理的本项目服务，请先通过原入口停止")
    installed = read_json(MANIFEST)
    data_dirs = [Path(p) for p in installed.get("data_dirs", [])]
    # Only generated runtime directories are candidates; source, user paths and model assets are excluded.
    targets = [STATE]
    targets += [
        ROOT / name
        for name in installed.get("owned", [])
        if name in ("web/dist", "web/node_modules")
    ]
    if args.purge:
        default = (ROOT / "web/.local").resolve()
        if any(path.resolve() != default for path in data_dirs):
            raise ControlError(
                "已使用外部数据目录，请先备份并自行管理该目录；本脚本只清理项目默认数据目录"
            )
        targets.append(ROOT / "web/.local")
        if not args.yes:
            if not sys.stdin.isatty():
                raise ControlError(
                    "清除观测和页面数据需要交互确认，自动化可显式提供 --purge --yes"
                )
            answer = input(
                f"将删除 {ROOT / 'web/.local'} 中全部观测、证据与页面。输入 FUJING 确认："
            )
            if answer != "FUJING":
                raise ControlError("未确认数据清除，操作已取消")
    for path in targets:
        if path.is_symlink():
            raise ControlError(f"清理路径为符号链接，已取消：{path}")
    stop()
    for path in targets:
        if path.exists():
            shutil.rmtree(path)
    print("已卸载本脚本管理的运行环境和生成组件")
    if args.purge:
        print("默认数据目录已清除")
    else:
        print("观测与页面数据保存在数据目录，可再次 start 恢复运行")


def main():
    parser = argparse.ArgumentParser(description="伏镜本机原型生命周期管理（Linux）")
    sub = parser.add_subparsers(dest="action", required=True)
    s = sub.add_parser("start", help="安装依赖、构建并在后台启动")
    s.add_argument("--port", type=int, default=8768)
    s.add_argument("--site-port", type=int)
    s.add_argument("--site-host", default="127.0.0.1")
    sub.add_parser("stop", help="优雅停止本脚本启动的进程")
    sub.add_parser("status", help="查看进程与就绪状态").add_argument(
        "--json", action="store_true"
    )
    u = sub.add_parser("uninstall", help="停止并卸载管理的运行组件")
    u.add_argument(
        "--purge", action="store_true", help="同时清除项目默认观测与页面数据"
    )
    u.add_argument("--yes", action="store_true", help="确认清除默认数据目录")
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 10):
            raise ControlError("需要 Python 3.10 或以上版本")
        if sys.platform != "linux":
            raise ControlError("当前管理脚本使用 Linux /proc 和文件锁")
        with locked():
            if args.action == "start":
                return start(args)
            if args.action == "stop":
                stop()
            elif args.action == "status":
                return status(args.json)
            else:
                uninstall(args)
        return 0
    except (ControlError, subprocess.CalledProcessError, OSError, ValueError) as exc:
        print(f"伏镜管理失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
