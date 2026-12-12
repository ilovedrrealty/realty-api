// In-browser PDF.js, no native renderer installation, model or external transport.
import { readFile, writeFile, lstat } from 'node:fs/promises'
const check = (value, reason) => { if (!value) throw Error(reason) }
export async function inspectPdf(context, filename, expected, options = {}) {
  check(/^(en|es)-(listing|partial|complete)-(basic|detailed)\.pdf$/.test(filename), 'FINITE_PDF_NAME')
  const retain = options.retain !== false, path = options.inputPath ?? '/synthetic-evidence/' + filename, meta = await lstat(path)
  check(retain ? path === '/synthetic-evidence/' + filename : path.startsWith('/tmp/') && !path.includes('..'), 'OWNED_PDF_INPUT_PATH')
  check(meta.isFile() && !meta.isSymbolicLink() && meta.size > 1000 && meta.size <= 5 * 1024 * 1024, 'BOUNDED_SYNTHETIC_PDF')
  const bytes = await readFile(path); check(bytes.subarray(0, 5).toString() === '%PDF-', 'NATIVE_PDF_BYTES')
  const page = await context.newPage()
  await page.goto('http://127.0.0.1:4176/__ci/pdf-reader/', { waitUntil: 'domcontentloaded' })
  const result = await page.evaluate(async ({ data, expected }) => {
    const pdfjs = await import('/__ci/pdfjs/build/pdf.mjs')
    pdfjs.GlobalWorkerOptions.workerSrc = '/__ci/pdfjs/build/pdf.worker.mjs'
    const bytes = Uint8Array.from(atob(data), character => character.charCodeAt(0))
    const task = pdfjs.getDocument({ data: bytes, standardFontDataUrl: '/__ci/pdfjs/standard_fonts/',
      cMapUrl: '/__ci/pdfjs/cmaps/', cMapPacked: true, wasmUrl: '/__ci/pdfjs/wasm/',
      isEvalSupported: false, disableAutoFetch: true, disableStream: true, useSystemFonts: false })
    const doc = await task.promise
    if (doc.numPages < 1 || doc.numPages > 60 || expected.kind === 'detailed' && doc.numPages < 2) throw Error('PDF_PAGE_COUNT')
    const metadata = await doc.getMetadata()
    if (metadata.info.Language !== expected.locale) throw Error('PDF_LANGUAGE')
    const pages = [], allText = [], links = []; let imageOperators = 0, colored = 0
    for (let index = 1; index <= doc.numPages; index++) {
      const current = await doc.getPage(index), viewport = current.getViewport({ scale: 1 })
      if (Math.abs(viewport.width - 612) > 0.01 || Math.abs(viewport.height - 792) > 0.01) throw Error('LETTER_PAGE')
      const content = await current.getTextContent()
      const items = content.items.filter(item => typeof item.str === 'string' && item.str.trim())
      if (!items.length) throw Error('EMPTY_TEXT_PAGE')
      for (const item of items) {
        const [,,,, x, y] = item.transform
        if (![x, y, item.width, item.height].every(Number.isFinite) || x < 40 || x + item.width > 572 || y < 29 || y > 766) throw Error('TEXT_OUTSIDE_PRINTABLE_BOUNDS')
      }
      const text = items.map(item => item.str).join(' ')
      if (!text.includes('I LOVE DR REALTY') || !text.includes(index + ' / ' + doc.numPages)) throw Error('PAGE_HEADER_FOOTER')
      allText.push(text)
      const annotations = await current.getAnnotations({ intent: 'display' })
      links.push(...annotations.filter(item => item.subtype === 'Link').map(item => item.url ?? item.unsafeUrl ?? ''))
      const operations = await current.getOperatorList()
      const imageOps = [pdfjs.OPS.paintImageXObject, pdfjs.OPS.paintInlineImageXObject, pdfjs.OPS.paintImageXObjectRepeat]
      imageOperators += operations.fnArray.filter(value => imageOps.includes(value)).length
      const canvas = document.createElement('canvas'); canvas.width = 612; canvas.height = 792
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      if (!ctx) throw Error('CANVAS_REQUIRED')
      await current.render({ canvas, canvasContext: ctx, viewport, background: '#ffffff' }).promise
      const pixels = ctx.getImageData(0, 0, 612, 792).data
      let ink = 0, pageColor = 0
      for (let offset = 0; offset < pixels.length; offset += 4) {
        const r = pixels[offset], g = pixels[offset + 1], b = pixels[offset + 2]
        if (r < 235 || g < 235 || b < 235) ink++
        if (g > 100 && g > r * 1.6 && g > b * 1.6) pageColor++
      }
      if (ink < 400 || pageColor < 0) throw Error('BLANK_RENDERED_PAGE')
      colored += pageColor
      pages.push({ index, png: canvas.toDataURL('image/png').split(',')[1], text_items: items.length, ink })
      canvas.width = canvas.height = 1; current.cleanup()
    }
    const text = allText.join(' '), normalized = value => String(value).normalize('NFC').replace(/\s+/g, ' ').trim()
    const required = [expected.title, expected.kindLabel, expected.factsLabel, 'USD', '100,000']
    for (const value of required) if (!normalized(text).includes(normalized(value))) throw Error('PDF_KNOWN_FACT_OR_LABEL')
    if (text.includes('OWNED PRIVATE') || text.includes('synthetic@example.com') || text.includes('owned@example.com')) throw Error('PRIVATE_FIELDS_IN_PDF')
    if (!links.includes(expected.canonical)) throw Error('CANONICAL_LINK_REQUIRED')
    if (expected.photoFault) {
      if (imageOperators !== 0 || colored !== 0 || !text.includes(expected.unavailablePhotoLabel) || !text.includes(expected.unavailableCountLabel)) throw Error('PHOTO_FAILURE_EXPLICIT_PLACEHOLDER')
    } else if (imageOperators !== (expected.kind === 'basic' ? 1 : 2) || colored < 500) throw Error('EXACT_BASIC_OR_DETAILED_PHOTO_GALLERY')
    if (expected.kind === 'detailed') {
      if (!text.includes(expected.assumptionsLabel)) throw Error('PDF_ASSUMPTIONS')
      if (!links.some(value => value.startsWith('https://ilovedrrealty.com/calculator/?listing=' + expected.id + '#deal='))) throw Error('PROPERTY_BOUND_RESTORABLE_ANALYSIS_LINK')
      if (expected.scope !== 'complete') {
        if (!text.includes(expected.missingLabel) || text.includes(expected.cashFlowLabel + ':')) throw Error('NO_INVENTED_RETURN')
      } else if (!text.includes(expected.cashFlowLabel) || !text.includes('5,640')) throw Error('CONFIRMED_CASH_RETURN')
    }
    await doc.destroy()
    return { pages, imageOperators, colored, canonical: true, language: expected.locale,
      restore: links.find(value => value.startsWith('https://ilovedrrealty.com/calculator/?listing=' + expected.id + '#deal=')) ?? null }
  }, { data: bytes.toString('base64'), expected })
  const base = filename.slice(0, -4)
  for (const rendered of retain ? result.pages : []) {
    const image = Buffer.from(rendered.png, 'base64')
    check(image.length > 1000 && image.length < 5 * 1024 * 1024 && image.subarray(0, 8).equals(Buffer.from([137,80,78,71,13,10,26,10])), 'BOUNDED_PAGE_PNG')
    await writeFile('/synthetic-evidence/' + base + '-page-' + String(rendered.index).padStart(2, '0') + '.png', image, { flag: 'wx', mode: 0o600 })
  }
  await page.close()
  return { name: filename, pages: result.pages.length, image_operators: result.imageOperators,
    rendered_color_pixels: result.colored, canonical_link: result.canonical, language: result.language, retained_for_review: retain,
    restore_url: result.restore, all_page_geometry_and_text_bounds: true, human_visual_review_pending: true }
}
