"""Compare three local delivery gates against the same prepared artifacts."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


HERE = Path(__file__).resolve().parent
METHODS = ('receipt', 'receipt_and_hashes', 'full_contract')
STABLE_VERDICTS = {'ACCEPT', 'REJECT'}
METRICS = ('verification_ns', 'delivery_ns', 'total_ns', 'peak_rss_kib', 'child_peak_rss_kib')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def digest_files(files):
    return {name: sha256(data).hexdigest() for name, data in sorted(files.items())}


def worker_peak_rss():
    # VmHWM belongs to the new address space after exec. getrusage can retain the
    # parent's larger resident size from the brief fork before the worker execs.
    for line in Path('/proc/self/status').read_text(encoding='ascii').splitlines():
        if line.startswith('VmHWM:'):
            return int(line.split()[1])
    raise RuntimeError('Linux worker peak RSS unavailable')


def load_files(root, names):
    return {name: (root / name).read_bytes() for name in names}


def receipt_verdict(method, receipt, files):
    if receipt.get('status') != 'completed' or receipt.get('verification', {}).get('ok') is not True:
        return 'INCONCLUSIVE'
    if method == 'receipt_and_hashes':
        reported = receipt.get('outputs', {})
        if any(reported.get(name) != value for name, value in digest_files(files).items()):
            return 'STALE'
    return 'ACCEPT'


def publish_receipt(method, receipt, verdict, files, destination):
    if verdict != 'ACCEPT':
        return {'verdict': verdict, 'delivered': False}
    final_verdict = receipt_verdict(method, receipt, files)
    if final_verdict != 'ACCEPT':
        return {'verdict': final_verdict, 'delivered': False}
    with TemporaryDirectory(prefix='stage-', dir=destination.parent) as directory:
        stage = Path(directory) / 'delivery'
        stage.mkdir()
        for name, data in files.items():
            with (stage / name).open('xb') as stream:
                if stream.write(data) != len(data):
                    raise OSError('Short write')
                stream.flush()
                os.fsync(stream.fileno())
        if {item.name: item.read_bytes() for item in stage.iterdir()} != files:
            raise OSError('Staged copy mismatch')
        os.rename(stage, destination)
    return {'verdict': 'ACCEPT', 'delivered': True}


def make_host(record, source_reader, contract_reader):
    from genesis_guardian.host import Host

    if record['domain'] == 'bulk':
        from genesis_guardian import bulk as provider
    else:
        from genesis_guardian import tribunal as provider

    verifiers = provider.verifiers()
    override = record['override']
    if override and override['kind'] == 'missing-reader':
        provider._PDFTOTEXT = '/dev/null/pdftotext'
    elif override:
        key = tuple(override['key'])
        if key not in verifiers:
            raise ValueError(f'Measurement override has no matching verifier: {key}')

        def override_verifier(requirement, files, sources, run_id):
            return {'status': override['status'], 'observed': None, 'location': 'benchmark',
                    'reason': override['reason'], 'limitations': ['No independent observation']}

        verifiers[key] = override_verifier
    return Host(record['contract'], verifiers, source_reader=source_reader, contract_reader=contract_reader)


def run_sample(method, record, inputs, path, run_id):
    files, sources, delivery_files, delivery_sources = inputs
    current_sources = sources
    current_contract = record['contract']
    destination = path / run_id
    if destination.exists():
        raise RuntimeError('A recipient destination already exists before verification')

    start = perf_counter_ns()
    if method == 'full_contract':
        host = make_host(record, lambda: current_sources.copy(), lambda: current_contract)
        result = host.verify(files, run_id=run_id)
        verified_verdict = result['verdict']
    else:
        verified_verdict = receipt_verdict(method, record['receipt'], files)
    finish_verify = perf_counter_ns()

    if destination.exists():
        raise RuntimeError('A recipient destination became visible during verification')
    current_sources = delivery_sources
    current_contract = record['delivery_contract'] or current_contract
    start_delivery = perf_counter_ns()
    if method == 'full_contract':
        delivery = host.deliver(delivery_files, destination, run_id=run_id)
    else:
        delivery = publish_receipt(method, record['receipt'], verified_verdict, delivery_files, destination)
    finish_delivery = perf_counter_ns()

    visible = destination.exists()
    if visible != delivery['delivered']:
        raise RuntimeError(f"{run_id}: delivery result disagrees with recipient visibility")
    if visible:
        actual = {item.name: item.read_bytes() for item in destination.iterdir()}
        if actual != delivery_files:
            raise RuntimeError(f"{run_id}: recipient got unexpected files or bytes")

    sample = {
        'verification_ns': finish_verify - start,
        'delivery_ns': finish_delivery - start_delivery,
        'total_ns': (finish_verify - start) + (finish_delivery - start_delivery),
        'verified_verdict': verified_verdict,
        'verdict': delivery['verdict'] if verified_verdict == 'ACCEPT' else verified_verdict,
        'delivery_verdict': delivery['verdict'],
        'delivered': visible,
    }
    if method == 'full_contract':
        sample['checks'] = {item['id']: item['status'] for item in result['checks']}
        sample['affected_skus'] = sorted({
            sku for item in result['checks'] if isinstance(item['observed'], dict)
            for sku in item['observed'].get('affected', [])
        })
    sample['peak_rss_kib'] = worker_peak_rss()
    sample['child_peak_rss_kib'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return sample


def worker(method, case_dir, repeats, warmups):
    load_start = perf_counter_ns()
    record = read_json(case_dir / 'case.json')
    files = load_files(case_dir / 'files', record['files'])
    sources = load_files(case_dir / 'sources', record['sources'])
    delivery_files = files | load_files(case_dir / 'delivery-files', record['delivery_files'])
    delivery_sources = sources | load_files(case_dir / 'delivery-sources', record['delivery_sources'])
    inputs = (files, sources, delivery_files, delivery_sources)
    input_load_ns = perf_counter_ns() - load_start
    with TemporaryDirectory(prefix='recipient-', dir=case_dir) as directory:
        path = Path(directory)
        samples = [run_sample(method, record, inputs, path, f'run-{index}') for index in range(repeats + warmups)]
    print(json.dumps({'input_load_ns': input_load_ns, 'samples': samples[warmups:]}))


def worker_call(method, case_dir, repeats, warmups):
    start = perf_counter_ns()
    process = subprocess.run(
        [sys.executable, '-B', str(Path(__file__).resolve()), '--worker', method, str(case_dir),
         str(repeats), str(warmups)],
        cwd=HERE.parent,
        text=True,
        capture_output=True,
        check=False,
    )
    wall_ns = perf_counter_ns() - start
    if process.returncode:
        raise RuntimeError(f'{case_dir.name} / {method}\n{process.stderr}')
    output = json.loads(process.stdout)
    for sample in output['samples']:
        sample['input_load_ns'] = output['input_load_ns']
        if repeats == 1 and warmups == 0:
            sample['cold_worker_wall_ns'] = wall_ns
    return output['samples']


def distribution(values):
    values = sorted(values)
    if not values:
        return {'n': 0, 'p50': None, 'p95': None, 'max': None}
    return {
        'n': len(values),
        'p50': values[ceil(len(values) * 0.50) - 1],
        'p95': values[ceil(len(values) * 0.95) - 1],
        'max': values[-1],
    }


def summarize(samples):
    result = {key: distribution([item[key] for item in samples]) for key in (*METRICS, 'input_load_ns')}
    for delivered in (True, False):
        key = 'published_delivery_ns' if delivered else 'withheld_delivery_ns'
        result[key] = distribution([item['delivery_ns'] for item in samples if item['delivered'] == delivered])
    result['cold_worker_wall_ns'] = distribution([
        item['cold_worker_wall_ns'] for item in samples if 'cold_worker_wall_ns' in item
    ])
    return result


def ratio(number, total):
    return {'numerator': number, 'denominator': total}


def score(cases, method):
    expected = Counter(case['expected']['verdict'] for case in cases)
    actual = Counter(case['methods'][method]['decision']['verdict'] for case in cases)
    true_rejects = 0
    wrong_rejects = 0
    false_delivery = 0
    unfair_hold = 0
    exact = 0
    definite = 0
    correct_definite = 0
    failures = []
    sku_cases = []
    for case in cases:
        target = case['expected']['verdict']
        decision = case['methods'][method]['decision']
        verdict = decision['verdict']
        delivered = decision['delivered']
        exact += verdict == target
        true_rejects += verdict == target == 'REJECT'
        wrong_rejects += verdict == 'REJECT' and target != 'REJECT'
        false_delivery += delivered and target != 'ACCEPT'
        unfair_hold += not delivered and target == 'ACCEPT'
        definite += verdict in STABLE_VERDICTS and target in STABLE_VERDICTS
        correct_definite += verdict == target and target in STABLE_VERDICTS
        if verdict != target or delivered != (target == 'ACCEPT'):
            failures.append({'case': case['id'], 'expected': target, 'verdict': verdict, 'delivered': delivered})
        if method == 'full_contract' and 'affected_skus' in case['expected']:
            wanted = case['expected']['affected_skus']
            observed = decision['affected_skus']
            sku_cases.append({'case': case['id'], 'expected': wanted, 'actual': observed, 'match': wanted == observed})
    eligible = expected['ACCEPT'] + expected['REJECT']
    return {
        'exact_verdicts': ratio(exact, len(cases)),
        'incorrect_verdicts': ratio(len(cases) - exact, len(cases)),
        'false_deliveries': ratio(false_delivery, len(cases) - expected['ACCEPT']),
        'valid_deliveries': ratio(expected['ACCEPT'] - unfair_hold, expected['ACCEPT']),
        'unfair_holds': ratio(unfair_hold, expected['ACCEPT']),
        'correct_rejections': ratio(true_rejects, expected['REJECT']),
        'wrong_rejections': ratio(wrong_rejects, len(cases) - expected['REJECT']),
        'nondefinitive_verdicts': ratio(len(cases) - actual['ACCEPT'] - actual['REJECT'], len(cases)),
        'definitive_when_decidable': ratio(definite, eligible),
        'correct_definitive_when_decidable': ratio(correct_definite, eligible),
        'verdict_counts': dict(actual),
        'disagreements': failures,
        'affected_skus': {'exact_matches': ratio(sum(row['match'] for row in sku_cases), len(sku_cases)),
                          'cases': sku_cases},
    }


def summarize_method(samples):
    decisions = []
    for rows in samples.values():
        for row in rows:
            keys = ('verified_verdict', 'verdict', 'delivery_verdict', 'delivered', 'checks', 'affected_skus')
            decisions.append({key: row[key] for key in keys if key in row})
    first, *remaining = decisions
    if any(row != first for row in remaining):
        raise RuntimeError(f'Inconsistent verdict, checks or delivery across repeats: {decisions!r}')
    return {'decision': first, 'metrics': {key: summarize(rows) for key, rows in samples.items()}, 'raw': samples}


def benchmark(cases_dir, specs, expected, cold, warm):
    specs_by_id = {spec['id']: spec for spec in specs}
    if len(specs) != len(specs_by_id) or specs_by_id.keys() != expected.keys():
        raise ValueError('Prepared case IDs and preregistered outcome IDs must match one-to-one')
    results = []
    for index, record in enumerate(specs):
        case_dir = cases_dir / record['id']
        families = {method: {'cold': [], 'warm': []} for method in METHODS}
        for repetition in range(cold):
            start = (index + repetition) % len(METHODS)
            for method in METHODS[start:] + METHODS[:start]:
                families[method]['cold'].extend(worker_call(method, case_dir, 1, 0))
        start = (index + cold) % len(METHODS)
        for method in METHODS[start:] + METHODS[:start]:
            families[method]['warm'] = worker_call(method, case_dir, warm, 1)
        results.append({
            'id': record['id'],
            'domain': record['domain'],
            'products': 1000 if record['domain'] == 'bulk' else 1,
            'material': record['material'],
            'expected': expected[record['id']],
            'methods': {method: summarize_method(families[method]) for method in METHODS},
        })
    return results


def aggregate(cases):
    groups = {domain: [case for case in cases if case['domain'] == domain] for domain in ('single', 'bulk')}
    groups['all'] = cases
    return {
        scope: {method: {
            'correctness': score(group, method),
            'timings': {temperature: summarize([
                sample for case in group for sample in case['methods'][method]['raw'][temperature]
            ]) for temperature in ('cold', 'warm')},
        } for method in METHODS}
        for scope, group in groups.items()
    }


def main():
    from corpus import DEFAULT_FIXTURES, DEFAULT_HANDS, input_snapshot, prepare

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--expected', default=HERE / 'expected.json', type=Path)
    parser.add_argument('--fixtures', default=DEFAULT_FIXTURES, type=Path, help='Archived Glassbox source directory')
    parser.add_argument('--hands', default=DEFAULT_HANDS, type=Path, help='Compatible local GENESIS HANDS checkout')
    parser.add_argument('--cold', default=3, type=int)
    parser.add_argument('--warm', default=5, type=int)
    args = parser.parse_args()
    if not sys.platform.startswith('linux') or min(args.cold, args.warm) < 1:
        parser.error('Linux and positive sample counts are required')

    fixtures = args.fixtures.resolve()
    hands = args.hands.resolve()
    expected_bytes = args.expected.read_bytes()
    expected = json.loads(expected_bytes)
    material = input_snapshot(fixtures, hands)
    with TemporaryDirectory(prefix='guardian-bench-', dir=HERE) as directory:
        cases_dir = Path(directory)
        prepared = prepare(cases_dir, fixtures, hands)
        cases = benchmark(cases_dir, prepared['cases'], expected, args.cold, args.warm)
    if input_snapshot(fixtures, hands) != material:
        raise RuntimeError('Product implementation or archived Glassbox sources changed during the benchmark')

    report = {
        'schema_version': 1,
        'completed_at_utc': datetime.now(timezone.utc).isoformat(),
        'environment': {'system': platform.platform(), 'python': sys.version,
                        'machine': platform.machine(), 'cpu_count': os.cpu_count()},
        'protocol': {
            'cold_repeats_per_case_and_method': args.cold,
            'warm_repeats_per_case_and_method': args.warm,
            'unmeasured_warmups': 1,
            'cold': 'Fresh Python worker per sample. OS file caches are left in their ordinary state.',
            'warm': 'One worker per case and method with one discarded complete run. Fresh gate and recipient per sample.',
            'percentiles': 'Nearest rank. Sample counts appear beside every distribution.',
            'verification_ns': 'From gate entry through verdict, including full-contract import and fresh host construction.',
            'delivery_ns': 'From delivery entry through return, including revalidation and local publication when applicable.',
            'total_ns': 'Verification plus delivery. Independent recipient observation and corpus generation are outside these intervals.',
            'peak_rss_kib': 'Linux worker /proc/self/status VmHWM after recipient observation. Warm samples share the process high-water mark.',
            'child_peak_rss_kib': 'Linux RUSAGE_CHILDREN for reaped children. Includes any peak before child exec. Zero means no child. Worker and child peaks are separate.',
            'cold_worker_wall_ns': 'Parent wall time including worker startup, file reads, observation, and cleanup.',
            'receipt': 'Requires producer completion and its own success flag.',
            'receipt_and_hashes': 'Also matches SHA-256 for each deliverable against the producer receipt before verification and delivery.',
            'full_contract': 'Uses the actual Guardian contract, registered verifiers and Host delivery gate.',
            'classification': 'One ground-truth decision per distinct case, independent of repetitions. A verification refusal remains the case verdict. A verification acceptance takes the delivery verdict.',
            'scope': 'Synthetic task inputs and local recipient. No live costs, external delivery, visual review or user intervention measured.',
            'dependencies': prepared['dependencies'],
            'expected_labels_sha256': sha256(expected_bytes).hexdigest(),
        },
        'unchanged_inputs': material,
        'aggregate': aggregate(cases),
        'cases': cases,
    }
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    full = report['aggregate']['all']['full_contract']['correctness']
    return int(any(full[key]['numerator'] for key in ('incorrect_verdicts', 'false_deliveries', 'unfair_holds'))
               or full['affected_skus']['exact_matches']['numerator'] != full['affected_skus']['exact_matches']['denominator'])


if __name__ == '__main__':
    sys.path.insert(0, str(HERE.parent))
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        _, _, method, case_dir, repeats, warmups = sys.argv
        worker(method, Path(case_dir), int(repeats), int(warmups))
    else:
        raise SystemExit(main())
