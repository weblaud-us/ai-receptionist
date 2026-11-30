// Renders the LaudLine logo as PNGs for e-mail (Gmail and Outlook don't show SVG).
//   node brand/build-email-logo.mjs
// Output: landing-page/public/email/laudline-logo.png (dark ink) and laudline-logo-white.png,
// served by the marketing site at /email/… and referenced by AI-receptionist-1/core/integrations/email_layout.py.
// Trimmed to the glyphs and rendered at 3x the size the e-mail shows (28px high).
import { mkdirSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import sharp from 'sharp'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')
const svg = readFileSync(join(root, 'brand', 'laudline.svg'), 'utf8')
const out = join(root, 'landing-page', 'public', 'email')
mkdirSync(out, { recursive: true })

const HEIGHT = 28 * 3
for (const [name, fill] of [['laudline-logo.png', '#05090C'], ['laudline-logo-white.png', '#FFFFFF']]) {
  const src = Buffer.from(svg.replace(/fill="#FFFFFF"/g, `fill="${fill}"`))
  const trimmed = await sharp(src, { density: 300 }).trim().png().toBuffer()
  const info = await sharp(trimmed).resize({ height: HEIGHT }).png({ compressionLevel: 9 }).toFile(join(out, name))
  console.log(`${name}: ${info.width}x${info.height} (shows at ${Math.round(info.width / 3)}x28)`)
}
