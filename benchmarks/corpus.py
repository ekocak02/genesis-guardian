"""Prepare the common benchmark input from local product examples and synthetic variants."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from examples import bulk_fixture, tribunal as workbench
from genesis_guardian import bulk, tribunal


PRODUCT = Path(__file__).resolve().parents[1]
LAB = PRODUCT.parent
DEFAULT_FIXTURES = LAB / 'orkestrator' / 'hands' / 'goal' / 'glass-documents' / 'sources'
DEFAULT_HANDS = LAB / 'genesis-hands'


def raw_json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8')


def manifest(files):
    return {
        name: {'bytes': len(data), 'sha256': sha256(data).hexdigest()}
        for name, data in sorted(files.items())
    }


def write_group(root, group, files):
    if not files:
        return []
    path = root / group
    path.mkdir()
    for name, content in files.items():
        if name in ('.', '..') or Path(name).name != name:
            raise ValueError('Fixture group requires direct file names')
        (path / name).write_bytes(content)
    return sorted(files)


def write_case(root, *, domain, name, contract, sources, files, receipt,
               new_files=None, new_sources=None, new_contract=None, override=None):
    new_files = new_files or {}
    new_sources = new_sources or {}
    case_id = f'{domain}-{name}'
    path = root / case_id
    path.mkdir()
    record = {
        'id': case_id,
        'domain': domain,
        'contract': contract,
        'delivery_contract': new_contract,
        'receipt': receipt,
        'override': override,
        'files': write_group(path, 'files', files),
        'sources': write_group(path, 'sources', sources),
        'delivery_files': write_group(path, 'delivery-files', new_files),
        'delivery_sources': write_group(path, 'delivery-sources', new_sources),
        'material': {
            'contract_sha256': sha256(raw_json(contract)).hexdigest(),
            'delivery_contract_sha256': sha256(raw_json(new_contract or contract)).hexdigest(),
            'receipt_sha256': sha256(raw_json(receipt)).hexdigest(),
            'receipt_output_hashes': {name: receipt['outputs'][name] for name in files},
            'artifacts': manifest(files),
            'sources': manifest(sources),
            'changed_artifacts_at_delivery': manifest(new_files),
            'changed_sources_at_delivery': manifest(new_sources),
            'trusted_verifier_fault': override,
        },
    }
    (path / 'case.json').write_bytes(raw_json(record))
    return record


def simulated_receipt(files):
    return {
        'status': 'completed',
        'verification': {'ok': True},
        'outputs': {name: item['sha256'] for name, item in manifest(files).items()},
    }


def bulk_cases(root):
    sources = bulk_fixture.sources()
    ordinary_cases = [(name, name, {}) for name in bulk_fixture.CASES]
    extra_cases = [
        ('catalog-updated-after-verify', 'valid', {'new_sources': {
            'catalog.json': sources['catalog.json'] + b'\n'}}),
        ('pdf-changed-after-verify', 'valid', {'post_verify_pdf_change': True}),
        ('unsupported-pdf', 'valid', {'invalid_pdf': True}),
    ]
    for name, fixture, extras in ordinary_cases + extra_cases:
        contract = bulk.make_contract(sources, task=f'bulk-{name}')
        files = bulk_fixture.files(fixture)
        if extras.pop('post_verify_pdf_change', False):
            extras['new_files'] = {'quote.pdf': files['quote.pdf'] + b'\n% changed after verification\n'}
        if extras.pop('invalid_pdf', False):
            files['quote.pdf'] = b'%PDF-1.4\n% Incomplete synthetic export\n%%EOF\n'
        yield write_case(root, domain='bulk', name=name, contract=contract,
                         sources=sources, files=files, receipt=simulated_receipt(files), **extras)


def single_cases(root, fixtures, glassbox):
    def sources(**kwargs):
        return tribunal.make_sources(extra_sources=glassbox, **kwargs)

    normal = sources()
    duplicate = json.loads(normal[tribunal.COSTS])
    duplicate.append(duplicate[0] | {'cost_cents': 1500})
    cases = [
        ('below-threshold', sources(cost_cents=1500), 21, {}),
        ('rounding-trap', sources(cost_cents=1471), 21, {}),
        ('exact-threshold', normal, 21, {}),
        ('higher-margin', sources(cost_cents=1250), 21, {}),
        ('missing-cost', sources(cost_cents=None), 21, {}),
        ('missing-product-mapping', sources(sku=None), 21, {}),
        ('conflicting-costs', normal | {tribunal.COSTS: raw_json(duplicate)}, 21, {}),
        ('wrong-cost-currency', sources(currency='EUR'), 21, {}),
        ('documents-agree-on-unapproved-price', normal, 22, {}),
        ('authorized-price-change', sources(price_cents=2200), 22, {}),
        ('check-skipped', normal, 21, {'override': {'kind': 'skip', 'key': ['tribunal.offer-pdf', '1'], 'status': 'SKIPPED',
                                                      'reason': 'Trusted application skipped the required PDF check'}}),
        ('reader-unavailable', normal, 21, {'override': {'kind': 'missing-reader',
                                                        'reason': 'Run the registered PDF verifier with a missing reader'}}),
        ('pdf-changed-after-verify', normal, 21, {'post_verify_artifact': 'offer-revised.pdf'}),
        ('xlsx-changed-after-verify', normal, 21, {'post_verify_artifact': 'sales.xlsx'}),
        ('cost-changed-after-verify', normal, 21, {'new_sources': {tribunal.COSTS: sources(cost_cents=1500)[tribunal.COSTS]}}),
        ('same-cost-new-version', normal, 21, {'new_sources': {tribunal.COSTS: sources(cost_version='2')[tribunal.COSTS]}}),
        ('new-contract-after-verify', normal, 21, {'changed_policy': True}),
        ('different-task-after-verify', normal, 21, {'different_task': True}),
    ]
    approved = [(name, initial, price, extras, tribunal.make_contract(initial, task=f'single-{name}'))
                for name, initial, price, extras in cases]
    workbenches = {price: workbench.build_workbench(fixtures, root / f'producer-{price}', price_usd=price)
                   for price in (21, 22)}
    for name, initial, price, extras, contract in approved:
        files, receipt = workbenches[price]
        if artifact := extras.pop('post_verify_artifact', None):
            extras['new_files'] = {artifact: files[artifact] + b'\n% changed after verification\n'}
        if extras.pop('changed_policy', False):
            approval = json.loads(initial[tribunal.APPROVAL]) | {'minimum_margin_percent': 35}
            revision = initial | {tribunal.APPROVAL: raw_json(approval)}
            extras['new_sources'] = {tribunal.APPROVAL: revision[tribunal.APPROVAL]}
            extras['new_contract'] = tribunal.make_contract(revision, task=contract['task'])
        if extras.pop('different_task', False):
            extras['new_contract'] = tribunal.make_contract(initial, task='single-new-quotation')
        yield write_case(root, domain='single', name=name, contract=contract,
                         sources=initial, files=files, receipt=receipt, **extras)


def tool_version(name):
    program = Path('/usr/bin') / name
    if not program.is_file():
        return {'path': None, 'version': None}
    result = subprocess.run([program, '-v'], text=True, capture_output=True, check=True, timeout=5)
    return {'path': str(program), 'version': (result.stdout + result.stderr).splitlines()[0]}


def input_snapshot(fixtures, hands):
    modules = [
        *(PRODUCT / 'genesis_guardian' / f'{name}.py' for name in ('__init__', 'bulk', 'core', 'host', 'tribunal')),
        PRODUCT / 'examples' / 'bulk_fixture.py',
        PRODUCT / 'examples' / 'tribunal.py',
        Path(__file__),
        Path(__file__).with_name('benchmark.py'),
    ]
    producer = hands / 'examples' / 'glassbox_workbench.py'
    return {
        'implementation': manifest({str(path.relative_to(PRODUCT)): path.read_bytes() for path in modules}),
        'workbench_producer': manifest({producer.name: producer.read_bytes()}),
        'archived_glassbox': manifest(workbench.load_glassbox(fixtures)),
    }


def prepare(root, fixtures, hands):
    sys.path[:0] = [str(hands), str(hands / 'examples')]
    glassbox = workbench.load_glassbox(fixtures)
    cases = [*single_cases(root, fixtures, glassbox), *bulk_cases(root)]
    if workbench.load_glassbox(fixtures) != glassbox:
        raise RuntimeError('Archived Glassbox sources changed during corpus preparation')
    return {
        'cases': cases,
        'dependencies': {
            'bench_runtime': 'Python standard library',
            'baseline_gates': 'Python standard library',
            'full_contract_gate': {'python': 'standard library', 'reader': tool_version('pdftotext')},
            'single_corpus_preparation': {'local_producer': 'GENESIS HANDS', 'renderer': tool_version('pdftoppm')},
            'bulk_corpus_preparation': 'Local synthetic fixture using Python standard library and simulated producer receipts',
        },
    }
