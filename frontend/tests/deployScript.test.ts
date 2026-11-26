import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { deploy } from '../scripts/deploy-to-portable.mjs'

function makeDist(root: string, tag: string) {
  const dist = join(root, `dist-${tag}`)
  mkdirSync(join(dist, 'assets'), { recursive: true })
  const jsName = `assets/index-${tag}.js`
  const cssName = `assets/index-${tag}.css`
  const html =
    `<!doctype html><html><head><title>MOAB2 Studio</title>` +
    `<script type="module" src="/${jsName}"></script>` +
    `<link rel="stylesheet" href="/${cssName}"></head><body><div id="root"></div></body></html>`
  writeFileSync(join(dist, 'index.html'), html, 'utf8')
  writeFileSync(join(dist, 'favicon.svg'), '<svg/>', 'utf8')
  writeFileSync(join(dist, jsName), `console.log("${tag}")`, 'utf8')
  writeFileSync(join(dist, cssName), `body{content:"${tag}"}`, 'utf8')
  return { dist, jsName, cssName }
}

describe('deploy-to-portable safety and build-meta contract', () => {
  it('refuses non-empty non-web directories without deleting user files', () => {
    const tmp = mkdtempSync(join(tmpdir(), 'm2dep-'))
    try {
      const { dist } = makeDist(tmp, 'safe1')
      const portableRoot = join(tmp, 'portable-root')
      mkdirSync(join(portableRoot, 'data'), { recursive: true })
      writeFileSync(join(portableRoot, 'app.py'), '# backend entry', 'utf8')
      writeFileSync(join(portableRoot, 'data', 'project.json'), '{"keep":true}', 'utf8')

      assert.throws(() => deploy(dist, portableRoot, '0.4.1', 'MIT\n'), /web directory/i)
      assert.equal(readFileSync(join(portableRoot, 'app.py'), 'utf8'), '# backend entry')
      assert.equal(readFileSync(join(portableRoot, 'data', 'project.json'), 'utf8'), '{"keep":true}')
    } finally {
      rmSync(tmp, { recursive: true, force: true })
    }
  })

  it('deploys with sha256 file hashes and preserves unrelated files on update', () => {
    const tmp = mkdtempSync(join(tmpdir(), 'm2dep-'))
    try {
      const first = makeDist(tmp, 'v1aaa')
      const second = makeDist(tmp, 'v2bbb')
      const webDir = join(tmp, 'web')
      mkdirSync(webDir, { recursive: true })

      deploy(first.dist, webDir, '0.4.1', 'Notice Text\n')
      const meta1 = JSON.parse(readFileSync(join(webDir, 'build-meta.json'), 'utf8'))
      assert.equal(meta1.source, 'moab2-studio')
      assert.equal(meta1.license_file, 'THIRD_PARTY_LICENSES.txt')
      assert.equal(Object.keys(meta1.files).length, 5)
      for (const [rel, expectedHash] of Object.entries(meta1.files)) {
        const actualHash = createHash('sha256').update(readFileSync(join(webDir, rel))).digest('hex')
        assert.equal(actualHash, expectedHash)
      }

      // Add an unrelated file inside web/ before re-deploying and ensure it survives.
      writeFileSync(join(webDir, 'user-note.txt'), 'keep me', 'utf8')
      deploy(second.dist, webDir, '0.4.1', 'Notice Text v2\n')

      assert.equal(readFileSync(join(webDir, 'user-note.txt'), 'utf8'), 'keep me')
      assert.equal(existsSync(join(webDir, first.jsName)), false)
      assert.equal(existsSync(join(webDir, first.cssName)), false)
      assert.equal(existsSync(join(webDir, second.jsName)), true)
      assert.equal(existsSync(join(webDir, second.cssName)), true)
      const meta2 = JSON.parse(readFileSync(join(webDir, 'build-meta.json'), 'utf8'))
      assert.ok(second.jsName in meta2.files)
      assert.ok(!(first.jsName in meta2.files))
    } finally {
      rmSync(tmp, { recursive: true, force: true })
    }
  })
})
