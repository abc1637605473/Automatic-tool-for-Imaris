import { createHash } from 'node:crypto'
import {
  constants, copyFileSync, lstatSync, mkdirSync, mkdtempSync, readFileSync,
  readdirSync, renameSync, rmdirSync, unlinkSync, writeFileSync,
} from 'node:fs'
import { basename, isAbsolute, parse, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const studioRoot = fileURLToPath(new URL('../', import.meta.url))
const defaultWeb = resolve(studioRoot, '../backend/web')
const noticeFile = 'THIRD_PARTY_LICENSES.txt'
const buildMeta = 'build-meta.json'
const entry = 'index.html'

function statIfPresent(path) {
  try {
    return lstatSync(path)
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }
}

function checkDirectory(path) {
  const { root } = parse(path)
  let current = root
  for (const part of relative(root, path).split(sep).filter(Boolean)) {
    if (process.platform === 'win32' && (/[:*?"<>|]/.test(part) || /[. ]$/.test(part))) {
      throw new Error(`Unsafe Windows path component: ${part}`)
    }
    current = resolve(current, part)
    const stat = statIfPresent(current)
    if (stat && !stat.isDirectory()) throw new Error(`Expected a real directory: ${current}`)
  }
}

function readRegular(path) {
  if (!statIfPresent(path)?.isFile()) throw new Error(`Expected a regular file: ${path}`)
  return readFileSync(path)
}

function entryAssets(html) {
  const references = [...html.matchAll(/(?:src|href)="\/(assets\/[^"]+)"/g)]
    .map((match) => match[1])
  if (!html.includes('<div id="root"></div>') ||
      !html.includes('MOAB2 Studio') ||
      references.length !== 2 ||
      references.some((name) => !/^assets\/index-[A-Za-z0-9_-]+\.(?:js|css)$/.test(name)) ||
      !references.some((name) => name.endsWith('.js')) ||
      !references.some((name) => name.endsWith('.css'))) {
    throw new Error('Expected a built MOAB2 Studio entry page with local JavaScript and CSS.')
  }
  return references
}

function bundleFiles(directory) {
  checkDirectory(directory)
  checkDirectory(resolve(directory, 'assets'))
  const html = readRegular(resolve(directory, entry))
  const files = new Map([[entry, html]])
  for (const name of ['favicon.svg', ...entryAssets(html.toString('utf8'))]) {
    files.set(name, readRegular(resolve(directory, name)))
  }
  return files
}

function previousFiles(target) {
  if (!statIfPresent(target) || readdirSync(target).length === 0) return new Set()
  if (basename(target).toLowerCase() !== 'web') {
    throw new Error('A nonempty deployment target must be a MOAB2 Studio web directory.')
  }
  const meta = JSON.parse(readRegular(resolve(target, buildMeta)).toString('utf8'))
  if (meta.source !== 'moab2-studio' || typeof meta.version !== 'string') {
    throw new Error('The target build metadata does not identify MOAB2 Studio.')
  }
  const owned = new Set(bundleFiles(target).keys())
  owned.add(buildMeta)
  if (meta.license_file === noticeFile) {
    readRegular(resolve(target, noticeFile))
    owned.add(noticeFile)
  }
  return owned
}

function within(root, path) {
  const difference = relative(root, path)
  return difference === '' || (!isAbsolute(difference) && difference !== '..' && !difference.startsWith(`..${sep}`))
}

export function deploy(dist, target, version, notices) {
  dist = resolve(dist)
  target = resolve(target)
  if (within(target, dist) || within(dist, target) ||
      within(target, studioRoot) || within(studioRoot, target) ||
      !parse(target).dir || target === parse(target).root) {
    throw new Error(`Unsafe deployment target: ${target}`)
  }
  const files = bundleFiles(dist)
  files.set(noticeFile, Buffer.from(notices))
  const fileHashes = Object.fromEntries(
    [...files.entries()].map(([name, contents]) => [
      name,
      createHash('sha256').update(contents).digest('hex'),
    ])
  )
  files.set(buildMeta, Buffer.from(JSON.stringify({
    version,
    built_at: new Date().toISOString(),
    source: 'moab2-studio',
    license_file: noticeFile,
    files: fileHashes,
  }, null, 2) + '\n'))

  checkDirectory(target)
  previousFiles(target)
  checkDirectory(resolve(target, 'assets'))
  mkdirSync(target, { recursive: true })
  const lock = resolve(target, '.moab2-web-deploy.lock')
  mkdirSync(lock)

  let staging
  let keepStaging = false
  const stagedFiles = []
  const rollback = []
  try {
    // The lock is the only new entry when the target was empty.
    const previous = readdirSync(target).length === 1
      ? new Set()
      : previousFiles(target)
    const additions = []
    for (const [name, contents] of files) {
      const path = resolve(target, name)
      if (statIfPresent(path)) {
        if (!previous.has(name)) throw new Error(`Unowned deployment file collision: ${path}`)
        if (name.startsWith('assets/')) {
          if (!readRegular(path).equals(contents)) throw new Error(`Conflicting hashed asset: ${path}`)
          continue
        }
      }
      additions.push([name, contents])
    }
    staging = mkdtempSync(resolve(target, '.moab2-web-stage-'))
    const staged = new Map()
    for (const [name, contents] of additions) {
      const path = resolve(staging, `new-${staged.size}`)
      stagedFiles.push(path)
      writeFileSync(path, contents, { flag: 'wx' })
      staged.set(name, path)
    }

    const assetDir = resolve(target, 'assets')
    if (!statIfPresent(assetDir)) {
      mkdirSync(assetDir)
      rollback.push(() => rmdirSync(assetDir))
    }
    // Keep the old entry usable until all of the new assets are in place.
    const installOrder = [...staged.keys()].filter((name) => name !== entry)
    installOrder.push(entry)
    for (const name of installOrder) {
      const path = resolve(target, name)
      if (previous.has(name)) {
        const backup = resolve(staging, `old-${stagedFiles.length}`)
        stagedFiles.push(backup)
        copyFileSync(path, backup, constants.COPYFILE_EXCL)
        renameSync(staged.get(name), path)
        rollback.push(() => renameSync(backup, path))
      } else {
        copyFileSync(staged.get(name), path, constants.COPYFILE_EXCL)
        rollback.push(() => unlinkSync(path))
      }
    }
    for (const name of previous) {
      if (files.has(name)) continue
      const path = resolve(target, name)
      const backup = resolve(staging, `old-${stagedFiles.length}`)
      stagedFiles.push(backup)
      renameSync(path, backup)
      rollback.push(() => renameSync(backup, path))
    }
  } catch (error) {
    const failures = []
    for (const undo of rollback.reverse()) {
      try {
        undo()
      } catch (failure) {
        failures.push(failure)
      }
    }
    if (failures.length) {
      keepStaging = true
      throw new AggregateError([error, ...failures], `Deployment rollback incomplete; backups are in ${staging}`)
    }
    throw error
  } finally {
    try {
      if (staging && !keepStaging) {
        for (const path of stagedFiles) {
          if (statIfPresent(path)) unlinkSync(path)
        }
        rmdirSync(staging)
      }
    } finally {
      rmdirSync(lock)
    }
  }
}

function bundleNotices() {
  const packages = {
    'lucide-react': 'LICENSE',
    react: 'LICENSE',
    'react-dom': 'LICENSE',
    scheduler: 'LICENSE',
    tailwindcss: 'LICENSE',
    vite: 'LICENSE.md',
    rolldown: 'LICENSE',
  }
  return Object.entries(packages).map(([name, licenseFile]) => {
    const directory = resolve(studioRoot, 'node_modules', name)
    const { version } = JSON.parse(readRegular(resolve(directory, 'package.json')).toString('utf8'))
    let license = readRegular(resolve(directory, licenseFile)).toString('utf8')
    if (name === 'vite') license = license.split('# Licenses of bundled dependencies')[0]
    return `--- ${name} ${version} ---\n\n${license.trim()}\n`
  }).join('\n')
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const target = process.env.MOAB2_PORTABLE_WEB ?? defaultWeb
  try {
    const { version } = JSON.parse(readRegular(resolve(studioRoot, 'package.json')).toString('utf8'))
    const dist = resolve(studioRoot, 'dist')
    const notices = bundleNotices()
    if (process.argv.includes('--check')) {
      const expected = bundleFiles(dist)
      expected.set(noticeFile, Buffer.from(notices))
      const meta = JSON.parse(readRegular(resolve(target, buildMeta)).toString('utf8'))
      if (meta.version !== version || Object.keys(meta.files).length !== expected.size) {
        throw new Error('Packaged web bundle is out of date. Run npm run deploy.')
      }
      for (const [name, contents] of expected) {
        const hash = createHash('sha256').update(contents).digest('hex')
        if (meta.files[name] !== hash || !contents.equals(readRegular(resolve(target, name)))) {
          throw new Error('Packaged web bundle is out of date. Run npm run deploy: ' + name)
        }
      }
      console.log('Packaged web bundle is current.')
    } else {
      deploy(dist, target, version, notices)
      console.log(`Deployed moab2-studio v${version} -> ${resolve(target)}`)
    }
  } catch (error) {
    console.error(error.message)
    process.exitCode = 1
  }
}
