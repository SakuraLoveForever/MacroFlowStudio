"""Offline voucher allocation; no client, inventory mutation, or operation execution.

Recipes and allocation rules reuse the project's historical d3cdb646 implementation.
The bundled catalog is a historical snapshot, not a claim about today's game data.
Callers supply confirmed activation/inventory snapshots and clear ``pending`` only
after reconciling the previous operation. This module returns one proposed action.
"""
from collections import defaultdict
import json
from pathlib import Path


def load_catalog():
    """Load the 576 recipes with their original source hashes retained in JSON."""
    path = Path(__file__).with_name('collection_vouchers_catalog.json')
    return json.loads(path.read_text('utf-8'))['recipes']


def next_action(recipes, active, amounts, *, now, pending=None, deferred=()):
    """Propose one compose/activate operation from confirmed, unchanged inputs.

    Shared roots finish each complete tier in stage order. Separate roots finish
    each stage's own chain independently. An unresolved previous operation blocks
    planning, including another activation using already-present inventory.
    """
    if pending is not None:
        return None
    by_tid = {row['target_tid']: row for row in recipes}
    groups = defaultdict(list)
    for row in sorted(recipes, key=lambda row: (row['chapter_order'], row['tier_order'], row['order'])):
        groups[row['chapter_id'], row['root_tid']].append(row)

    def produce(row, wanted, seen):
        if row['target_tid'] in seen or not row['starts_at'] <= now <= row['ends_at']:
            return None
        if row['input_tid'] == row['target_tid']:
            return None  # Drop-only proof: the original catalog includes a no-op 1:1 recipe.
        shortage = wanted - amounts.get(row['target_tid'], 0)
        if shortage <= 0:
            return None
        source = by_tid.get(row['input_tid'])
        if source is not None and source['favorite_id'] not in active:
            return None  # A lower proof is spendable only after confirmed activation.
        possible = amounts.get(row['input_tid'], 0) // row['input_amount']
        if possible:
            return {'kind': 'compose', 'recipe': row, 'count': min(10, shortage, possible)}
        if source is None:
            return None
        return produce(source, row['input_amount'], seen | {row['target_tid']})

    for rows in groups.values():
        row = next((row for row in rows if row['favorite_id'] not in active), None)
        if row is None:
            continue
        if amounts.get(row['target_tid'], 0) >= 1:
            action = {'kind': 'activate', 'recipe': row, 'count': 1}
        else:
            action = produce(row, 1, set())
        if action is not None and (action['kind'], action['recipe']['recipe_id']) not in deferred:
            return action
    return None
