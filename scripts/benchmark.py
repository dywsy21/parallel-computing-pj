#!/usr/bin/env python3
"""Run checked benchmark trials and write the measured samples as CSV."""

import argparse
import csv
import io
import random
import select
import shlex
import subprocess
import sys
import uuid

SORT_SIZES = "1000,10000,100000,1000000,10000000"
MATRIX_SIZES = "128,256,512,1024,2048"
COUNTS = (1, 2, 4, 8)
SORT_HEADER = ("size", "threads", "trial", "elapsed_ms")
MATRIX_HEADER = ("size", "workers", "trial", "end_to_end_ms", "max_compute_ms")


def cpu_list(text):
    try:
        cpus = tuple(map(int, text.split(",")))
    except ValueError as error:
        raise argparse.ArgumentTypeError("use a comma-separated list of CPU IDs") from error
    if any(cpu < 0 for cpu in cpus) or len(set(cpus)) != len(cpus):
        raise argparse.ArgumentTypeError("CPU IDs must be distinct and nonnegative")
    return cpus


def csv_rows(output, header):
    reader = csv.reader(io.StringIO(output))
    if tuple(next(reader, ())) != header:
        raise RuntimeError("unexpected benchmark CSV header")
    return reader


def run_sort(args):
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("batch", *SORT_HEADER))
    cases = [(size, count) for size in args.sizes.split(",") for count in COUNTS]
    rng = random.Random(2026)
    for batch in range(1, args.batches + 1):
        rng.shuffle(cases)
        for size, count in cases:
            mask = ",".join(map(str, args.cpus[:count]))
            output = subprocess.check_output(
                [
                    "taskset", "-c", mask, args.binary, size, str(count),
                    str(args.repeats), str(args.warmups),
                ],
                text=True,
            )
            writer.writerows([batch, *row] for row in csv_rows(output, SORT_HEADER))
            sys.stdout.flush()


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


def matrix_session(coordinator, worker_commands):
    master = subprocess.Popen(
        coordinator, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    workers = []
    try:
        if not select.select([master.stderr], [], [], 45)[0]:
            raise RuntimeError("coordinator did not start listening within 45 seconds")
        readiness = master.stderr.readline().strip()
        if readiness != "listening":
            raise RuntimeError(f"coordinator did not start listening: {readiness}")

        for command in worker_commands:
            workers.append(subprocess.Popen(command, stdout=subprocess.DEVNULL))
        output, stderr = master.communicate()
        if master.returncode:
            raise RuntimeError(f"coordinator failed: {stderr.strip()}")
        for worker in workers:
            if worker.wait(timeout=15):
                raise RuntimeError(f"worker exited with status {worker.returncode}")
        return output
    finally:
        stop(master)
        for worker in workers:
            stop(worker)


def matrix_plans(args, placements):
    rng = random.Random(2026)
    placements = list(placements)
    sizes = args.sizes.split(",")
    for batch in range(1, args.batches + 1):
        rng.shuffle(placements)
        rng.shuffle(sizes)
        yield batch, placements, ",".join(sizes)


def coordinator_args(args, bind, count, sizes):
    return [
        "coordinator", bind, str(args.port), str(count), sizes,
        str(args.repeats), str(args.warmups),
    ]


def publish_matrix(writer, placement, batch, output):
    writer.writerows([placement, batch, *row] for row in csv_rows(output, MATRIX_HEADER))
    sys.stdout.flush()


def run_docker(args):
    if args.coordinator_cpu in args.cpus[:max(COUNTS)]:
        raise ValueError("give the coordinator a CPU outside the worker set")
    network = "parallel-pj-" + uuid.uuid4().hex[:8]
    create = ["docker", "network", "create", "--internal"]
    if args.subnet:
        create.extend(["--subnet", args.subnet])
    subprocess.run([*create, network], check=True, stdout=subprocess.DEVNULL)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("placement", "batch", *MATRIX_HEADER))

    def container(name, cpu):
        return [
            "docker", "run", "--rm", "--read-only", "--name", name,
            "--network", network, "--cpuset-cpus", str(cpu), args.image,
        ]

    try:
        for batch, counts, sizes in matrix_plans(args, COUNTS):
            for count in counts:
                master = network + "-coordinator"
                names = [f"{network}-worker-{rank}" for rank in range(count)]
                workers = [
                    [*container(name, args.cpus[rank]), "worker", master, str(args.port)]
                    for rank, name in enumerate(names)
                ]
                try:
                    output = matrix_session(
                        [*container(master, args.coordinator_cpu),
                         *coordinator_args(args, "0.0.0.0", count, sizes)],
                        workers,
                    )
                except BaseException:
                    subprocess.run(
                        ["docker", "container", "rm", "--force", master, *names],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    )
                    raise
                publish_matrix(writer, "docker", batch, output)
    finally:
        subprocess.run(["docker", "network", "rm", network], check=True,
                       stdout=subprocess.DEVNULL)


def ssh(host, *command):
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host,
            shlex.join(command)]


MAC_TUNNEL = """
set -eu
target=$1
port=$2
binary=$3
control_dir=$(mktemp -d /tmp/pj-matrix.XXXXXXXX)
control="$control_dir/control"
cleanup() {
    ssh -S "$control" -O exit "$target" >/dev/null 2>&1 || true
    rmdir "$control_dir"
}
trap cleanup EXIT
ssh -T -fNM -S "$control" -o BatchMode=yes -o ConnectTimeout=10 \
    -o ControlPersist=no -o ExitOnForwardFailure=yes \
    -L "127.0.0.1:$port:127.0.0.1:$port" "$target"
"$binary" worker 127.0.0.1 "$port"
"""


def run_lan(args):
    if args.coordinator_cpu == args.ubuntu_cpu:
        raise ValueError("give the coordinator and Ubuntu worker different CPUs")
    if args.ssh_tunnel_target and args.bind != "127.0.0.1":
        raise ValueError("use --bind 127.0.0.1 with SSH forwarding")
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("placement", "batch", *MATRIX_HEADER))
    ubuntu = ssh(
        args.ubuntu_host, "taskset", "-c", str(args.ubuntu_cpu), args.ubuntu_binary,
        "worker", args.bind, str(args.port),
    )
    mac = ssh(args.mac_host, args.mac_binary, "worker", args.bind, str(args.port))
    if args.ssh_tunnel_target:
        mac = ssh(
            args.mac_host, "sh", "-c", MAC_TUNNEL, "pj-matrix",
            args.ssh_tunnel_target, str(args.port), args.mac_binary,
        )
    configurations = {"ubuntu": [ubuntu], "mac": [mac], "mixed": [ubuntu, mac]}
    for batch, placements, sizes in matrix_plans(args, configurations):
        for placement in placements:
            workers = configurations[placement]
            coordinator = ssh(
                args.ubuntu_host, "taskset", "-c", str(args.coordinator_cpu),
                args.ubuntu_binary, *coordinator_args(args, args.bind, len(workers), sizes),
            )
            publish_matrix(writer, placement, batch, matrix_session(coordinator, workers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profiles = parser.add_subparsers(dest="profile", required=True)
    sort = profiles.add_parser("sort", help="thread scaling on a Linux host")
    sort.add_argument("--binary", default="./build/merge_sort")
    sort.add_argument("--cpus", type=cpu_list, required=True)
    sort.set_defaults(run=run_sort, default_sizes=SORT_SIZES, default_repeats=9)

    docker = profiles.add_parser("docker", help="worker scaling on a private Docker bridge")
    docker.add_argument("--image", default="parallel-computing-pj:bench")
    docker.add_argument("--cpus", type=cpu_list, required=True)
    docker.add_argument("--subnet", help="unused CIDR for the temporary Docker network")
    docker.set_defaults(run=run_docker)

    lan = profiles.add_parser("lan", help="TCP across the Ubuntu and Mac machines")
    lan.add_argument("--ubuntu-host", default="homelab-server")
    lan.add_argument("--mac-host", default="homelab-mac")
    lan.add_argument("--ubuntu-binary", required=True)
    lan.add_argument("--mac-binary", required=True)
    lan.add_argument("--ubuntu-cpu", type=int, required=True)
    lan.add_argument("--bind", required=True)
    lan.add_argument("--ssh-tunnel-target", help="Ubuntu SSH user@host reachable from the Mac")
    lan.set_defaults(run=run_lan)

    for profile in (docker, lan):
        profile.add_argument("--port", type=int, default=39127)
        profile.add_argument("--coordinator-cpu", type=int, required=True)
        profile.set_defaults(default_sizes=MATRIX_SIZES, default_repeats=7)
    for profile in (sort, docker, lan):
        profile.add_argument("--sizes", help="comma-separated sizes")
        profile.add_argument("--repeats", type=int)
        profile.add_argument("--warmups", type=int, default=2)
        profile.add_argument("--batches", type=int, default=3)

    args = parser.parse_args()
    if hasattr(args, "cpus") and len(args.cpus) < max(COUNTS):
        parser.error(f"provide at least {max(COUNTS)} available CPUs")
    if args.batches < 1:
        parser.error("provide at least one batch")
    args.sizes = args.default_sizes if args.sizes is None else args.sizes
    args.repeats = args.default_repeats if args.repeats is None else args.repeats
    try:
        args.run(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
