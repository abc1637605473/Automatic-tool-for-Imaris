"""Compare a reference execution manifest with a batch run's per-field manifests."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path, help='Reference execution_manifest.json')
    parser.add_argument('batch', type=Path, help='Batch run directory containing field_jobs/')
    args = parser.parse_args()
    reference = json.loads(args.reference.read_text(encoding='utf-8'))
    by_key = {row['key']: row for row in reference['approved']}
    manifests = sorted(args.batch.glob('field_jobs/*/execution_manifest.json'))
    if not manifests:
        parser.error('No field_jobs/*/execution_manifest.json found in the batch directory')
    for manifest in manifests:
        rows = json.loads(manifest.read_text(encoding='utf-8'))['approved']
        for row in rows:
            if row['key'] not in by_key:
                parser.error('ROI missing from reference: ' + row['key'])
            old = by_key[row['key']]
            print(json.dumps({
                'image': row['image'],
                'roi_equal': old['native_roi'] == row['native_roi'],
                'old_spacing': old['native_metadata']['spacing_xyz_um'],
                'new_spacing': row['native_metadata']['spacing_xyz_um'],
                'old_extents': old['native_metadata']['extents'],
                'new_extents': row['native_metadata']['extents'],
            }, ensure_ascii=False))


if __name__ == '__main__':
    main()
