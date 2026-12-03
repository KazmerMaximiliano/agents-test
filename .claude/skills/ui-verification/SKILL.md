---
name: ui-verification
description: Procedure for verifying rendered UI with Playwright only. If a design exists it checks pixel-level fidelity; if not, it audits the screen for AI-slop patterns plus basic accessibility, responsiveness and PII exposure. Use it whenever a task changes screens, components, styles or layout in the web/mobile client, when someone asks whether the UI matches the design or Figma export, asks for a visual QA, a screenshot review or a "does it look generic / AI-made" check, or before closing any task that touched presentation code. Preloaded by the ui-visual-verifier subagent.
---

# ui-verification

All evidence comes from a real browser driven by **Playwright**: the
`mcp__playwright__*` tools for navigation, snapshots, evaluation and console,
and `scripts/visual-diff.mjs` for pixel comparison. Serena and other
code-intelligence MCPs are not available in the target environment. Judge the
rendered page, not the source code's intent.

## 0. Preconditions

1. Find the app URL. Use the one given in the prompt; otherwise look at the
   client's README / package scripts for the dev or preview command and port.
   Do not start long-running servers yourself unless the prompt says to. If
   nothing answers on the URL, the verdict is **FAIL (app not reachable)**.
2. Pick the mode:
   - **DESIGN mode** if `design/screens/*.png` exists for the affected
     screens, or the prompt provides design images.
   - **NO-DESIGN mode** otherwise.

## Design folder convention

```
design/
  screens/<screen>@<css-width>.png   e.g. login@390.png, login@1440.png (1x or 2x exports)
  design.md                          optional: routes per screen, tokens (colors, type scale,
                                     spacing, radii), tolerated threshold, states to capture
```

The width in the file name is the viewport in CSS pixels. A 2x export (image
twice as wide) is handled automatically. Figma frames are exported to this
folder, and the PNG is the source of truth.

## 1. DESIGN mode: the result must be identical

For every screen × width that has a design file:

1. **Render.** `browser_resize` to the width, `browser_navigate` to the
   screen's route, wait for the network to go idle and for the content, then
   `browser_take_screenshot` (full page). Put the app in the state the design
   shows (logged in, data loaded, the modal open…) using `browser_click` /
   `browser_type` before capturing.
2. **Pixel diff:**
   ```bash
   node .claude/skills/ui-verification/scripts/visual-diff.mjs \
     --url <url> --design design/screens/<screen>@<w>.png --out .ui-verify
   ```
   It prints JSON and saves `.ui-verify/<name>.actual.png` and `.diff.png`
   (changed pixels in red over a faded design). Exit 0 = PASS, 1 = FAIL,
   2 = could not run: report the `error` verbatim. The default threshold is
   `0` (identical, after a per-channel tolerance of 16 that absorbs
   antialiasing). Use a higher `--threshold` only when `design.md` declares
   one.
   - The script resolves Playwright from the project's `node_modules`. In a
     monorepo pass `--resolve-from <client package dir>`. If it is missing,
     report the install command it prints and keep going with step 3, but the
     screen cannot PASS without a diff.
   - For states that need interaction, the script only covers what is visible
     on load. Compare the MCP screenshot from step 1 against the design
     visually instead.
3. **Name every difference.** Open the design, the actual and the diff images
   with Read and describe each red cluster concretely: missing or extra
   section, order, size/position (px), color, font family/size/weight, spacing,
   radius, icon, copy. "Looks slightly different" is not a finding.
4. **Tokens.** For the key elements of each red cluster, run `browser_evaluate`
   with `getComputedStyle` (color, background-color, font-family, font-size,
   font-weight, line-height, padding, gap, border-radius) and compare against
   `design.md` tokens when present. This turns a visual hunch into a
   measurable finding.

Any real difference, or a size mismatch, is a **FAIL**. Scattered single-pixel
glyph-edge noise with no cluster is rendering noise. Mention it, but it does
not fail the screen if the script's percentage is within the declared
threshold.

## 2. NO-DESIGN mode: no AI slop

Capture each affected screen at **390, 768 and 1440** widths
(`browser_resize` + `browser_take_screenshot`) and read the accessibility tree
with `browser_snapshot`. Then walk this checklist. Each hit is a finding with
the screen, the width and the evidence.

**AI-slop patterns (P1 unless noted)**
- Generic purple/indigo/violet gradients, gradient text, or a neon glow that
  isn't part of a brand palette.
- Emoji used as icons or bullets. Decorative icons that carry no meaning.
- Glassmorphism / blur / heavy drop shadows used everywhere for no reason.
- Every block is the same `rounded-2xl` card with a shadow. Card-in-card
  nesting.
- Template landing layout: centered hero + 3 feature cards + CTA, applied to
  an app screen that should be task-oriented.
- Generic or filler copy: "Get started", "Unlock the power of…",
  "Seamless", lorem ipsum, invented stats ("10k+ users"), fake testimonials.
- Default type with no hierarchy (everything Inter/system at similar sizes),
  or more than two typefaces without reason.
- Spacing and colors off-scale: values not from the project's tokens, uneven
  gaps between siblings, misaligned edges.
- Pills/badges/chips sprinkled for decoration. Everything centered, including
  forms and data tables.
- Motion without purpose (bouncing, infinite pulses) that ignores
  `prefers-reduced-motion`.
- Data screens that hide the data: insurance users come to see policies,
  claims and payments. Marketing chrome above the fold of a logged-in screen
  is slop.

**Quality floor (P0 when it blocks use)**
- Contrast: use `browser_evaluate` to compute the WCAG ratio of text against
  its background for body text, muted text, buttons and links. Anything below
  4.5:1 (3:1 for large text) is a finding.
- Accessible names and roles: in `browser_snapshot`, every interactive element
  has a name, inputs have labels, and there are headings in order.
- Keyboard: `browser_press_key` Tab through the screen. Focus must be visible
  and the order logical, with no traps.
- Responsive: no horizontal scroll at 390
  (`document.documentElement.scrollWidth > innerWidth`), no clipped or
  overlapping text, touch targets of at least 44×44 at 390.
- States: loading, empty and error states exist and are distinguishable.
  Trigger them when you can (an empty filter, an invalid form submit).
- `browser_console_messages`: no errors or unhandled rejections.
- **PII (P0):** no unmasked DNI/CUIT, full card/CBU, email or policyholder
  data beyond what the screen needs, in the DOM, page title, URL or console.

## 3. Report

```
UI VERIFICATION: <DESIGN|NO-DESIGN> · <url>
screen@width            result   evidence
login@390               FAIL     .ui-verify/login@390.diff.png (3.2 %, header 24px taller)
...
Findings (most severe first, max 20):
login@390 [P0 pii] DNI shown unmasked in the profile card (snapshot: "DNI 30123456")
login@1440 [P1 design] primary button #3B82F6, design token --color-primary #0B3D91
...
VERDICT: PASS|FAIL
```

**PASS** requires evidence for every affected screen: a diff file or the
screenshots you inspected, and no P0/P1 findings. Without a browser there is
no evidence, and without evidence the verdict is FAIL.
