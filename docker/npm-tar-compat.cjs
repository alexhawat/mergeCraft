'use strict'

// Compatibility layer that lets npm's bundled packages (pacote, libnpmdiff,
// node-gyp) keep using the node-tar 7 stream API while the image ships the
// fixed node-tar 8 package. node-tar 8 replaced streams with promises and web
// streams; this shim adapts the four calls those packages make:
//
//   tar.x(opts)            -> Writable that extracts the piped archive
//   tar.extract(opts)      -> Promise for {file}, Writable for piped input
//   tar.c(opts, files)     -> Readable archive stream (with .concat())
//   tar.list(opts)         -> Writable that reports entries to opts.filter
//
// Everything is delegated to node-tar 8, so path/symlink containment, header
// parsing and decompression limits are the fixed implementation.

const { Readable, Writable } = require('node:stream')

const tar8 = require('tar')

function _input_from_options (options) {
  if (options.input !== undefined) {
    return options.input
  }
  if (options.file !== undefined) {
    return { file: options.file }
  }
  return null
}

function _extract_stream (options) {
  const chunks = []
  const sink = new Writable({
    write (chunk, _encoding, callback) {
      chunks.push(chunk)
      callback()
    },
    final (callback) {
      const source = _input_from_options(options)
      const run = source === null
        ? tar8.extract({ ...options, input: Buffer.concat(chunks) })
        : tar8.extract({ ...options, ...(typeof source === 'string' ? { file: source } : source) })
      run.then(() => {
        // pacote resolves on 'end'; a Writable only emits 'finish'.
        sink.emit('end')
        callback()
      }, callback)
    },
  })
  return sink
}

function x (options = {}) {
  return _extract_stream(options)
}

function extract (options = {}) {
  if (options.file !== undefined && options.input === undefined) {
    return tar8.extract(options)
  }
  return _extract_stream(options)
}

function _readable_from_web (webStream) {
  const nodeStream = Readable.fromWeb(webStream)
  // minipass-based callers (libnpmdiff) use .concat() to collect the archive.
  nodeStream.concat = async () => {
    const chunks = []
    for await (const chunk of nodeStream) {
      chunks.push(Buffer.from(chunk))
    }
    return Buffer.concat(chunks)
  }
  return nodeStream
}

function c (options = {}, files = []) {
  return _readable_from_web(tar8.create(options, files))
}

function list (options = {}) {
  const chunks = []
  const sink = new Writable({
    write (chunk, _encoding, callback) {
      chunks.push(chunk)
      callback()
    },
    final (callback) {
      const source = _input_from_options(options)
      const input = source === null ? Buffer.concat(chunks) : source
      const run = async () => {
        for await (const entry of tar8.entries(input, options)) {
          const body = await entry.bytes()
          const view = {
            path: entry.path,
            mode: entry.mode,
            type: entry.type,
            size: entry.size,
            concat: () => Buffer.from(body),
          }
          const onEntry = options.onentry || options.onEntry
          if (typeof onEntry === 'function') {
            await onEntry(view)
          }
          if (typeof options.filter === 'function') {
            options.filter(entry.path, view)
          }
        }
      }
      run().then(() => {
        sink.emit('end')
        callback()
      }, callback)
    },
  })
  return sink
}

// node-tar 7 alias for list(); npm's own getContents() calls tar.t({ onentry }).
function t (options = {}) {
  return list(options)
}

module.exports = { ...tar8, x, extract, c, list, t }
