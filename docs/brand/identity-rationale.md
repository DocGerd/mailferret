# mailferret identity

The product identity of mailferret, derived from DocGerdSoft ("the parent brand"). The neutral core, Geist type, grid, radii and the delta + datum construction are inherited. mailferret adds one accent (rose) and one reading of the mark (a ferret peeking out of the mail).

The personality is inherited too: an instrument, not a poster. For mailferret that includes saying what it does not do: reading mail changes nothing.

## Concept: Datum to envelope edge

The parent mark is an equilateral delta split by a horizontal datum slot. mailferret keeps the apex, the base, the edges and the 5.5-unit slot, and reads them as mail and ferret.

- **Mail.** The datum slot becomes the top edge of an open envelope. The lower band becomes the envelope, with a V fold cut at the same slot width. The favicon uses wider cuts so the fold stays visible at 16 px.
- **Ferret.** The upper triangle becomes a ferret's head peeking out of the envelope, snout up (the apex). An eye is cut from the triangle and a small round ear sits on its back edge. The ear is the only part that leaves the delta outline, by a few units.
- **Product meaning.** The ferret goes in, finds the message and comes back out. The envelope stays as it was: `EXAMINE`, `BODY.PEEK`, never `\Seen`.
- **Accent.** Rose, the colour of a ferret's nose. No other product of the parent brand uses it, and it stays out of status roles.

### Rejected directions

1. **Datum to burrow.** The parent mark with a half-round arch cut into its base. Rejected: it reads as neither mail nor ferret (a tunnel or a bridge) and needs a caption.
2. **Ferret face (nabla).** The delta turned upside down so the band becomes a face. Rejected: rotating the parent mark is the one misuse the parent forbids, it carries no mail cue, and at icon sizes it reads as a bear or a mouse.

A literal ferret silhouette was never a candidate: the parent forbids mascots, and the ferret is built only from the delta's own lines.

## Derivation from the parent brand

| Parent element | Status | mailferret value / reason |
|---|---|---|
| Neutral core (paper, surface, mist, hairline, graphite, ink) | **Inherited** | Verbatim, light and dark. |
| One accent per product, hue-rotated family | **Inherited** | Rose `#B0457E`. The other hues are taken by other products of the parent brand; rose is the family's last free hue. |
| Accent dark / strong / tint | **Adapted** | The parent defines only the light rose. Derived at the family's steps: dark `#E07AAE`, strong `#8B3764` / `#EC9CC4`, tint `#F8ECF2` / `#2A1620`, verified AA below. |
| On-accent text | **Adapted** | White in light; near-black `#0D0E10` in dark, because white on `#E07AAE` fails. |
| Status colors | **Inherited**, with a rule | Values verbatim. Rose and danger differ in hue but share their lightness (1.0:1), so the accent never marks status and every status carries a glyph and a word. |
| Chip text on accent wash | **Adapted** | The parent chip uses accent text on a 12% accent mix, 4.3:1 in rose on light. Chips use `accent-strong` on `accent-tint` (6.5:1). |
| Code block | **Inherited**, one fix | Ground, text and syntax colors verbatim. The comment color is lifted for mailferret only, from `#6A7079` (3.9:1) to `#7D838C` (5.1:1). |
| Mark: delta + datum slot, 100-unit box | **Adapted** | Apex, base, edges and slot verbatim; the ear (r = 5.4) bulges a few units past the left edge. The datum is the envelope's top edge, the lower band carries a V fold (5.5-unit cut, apex at y = 75), the upper triangle carries the ear and an eye (r = 2.7). |
| Favicon geometry | **Adapted** | Mark at 84% with 8-unit cuts, so the fold still renders at 16 px. `icon.svg` keeps the 62% mark for maskable crops. |
| Wordmark: Geist 600, -0.025em | **Inherited** | "mailferret", always lowercase, single color, outlined in the SVGs. |
| Lockup: mark + 1 px rule at 18% + wordmark | **Inherited** | Same metrics: mark 46, rule 34, type 28, gaps 16. |
| Icon field `#0D0E10`, 22% radius | **Inherited** | Rose mark (`#E07AAE`, 7.0:1) instead of white: one accent per product. |
| Artwork ground | **Inherited** | Parent near-black. |
| Endorsement | **Proposed** (the parent defines none) | "BY DOCGERDSOFT" in Geist Mono 500, uppercase, 0.16em, graphite, under the wordmark on the banner and the social card. |
| Copyright line | **Inherited** | The parent's line "© 2026 Patrick Kuhn", small, graphite, on the banner and the social card. |
| Type, spacing, radii, layout | **Inherited** | Geist + Geist Mono, 8 pt scale, 3/6/10/16 radii, 1080 px, 70ch. |

## Contrast (WCAG 2.1, computed)

| Pair | Light | Dark |
|---|---|---|
| ink on paper | 17.5 | 16.6 |
| graphite on paper | 5.8 | 7.0 |
| accent text on paper / surface | 5.1 / 5.3 | 7.0 / 6.5 |
| accent text on mist | 4.6 | 6.0 |
| on-accent on accent (button) | 5.3 | 7.0 |
| accent-strong on accent-tint (chip) | 6.5 | 8.2 (accent-strong) / 6.1 (accent) |
| success / warning / danger on surface | 5.1 / 4.7 / 5.2 | 7.8 / 7.8 / 5.8 |
| code text / comment / keyword on code-bg | 16.6 / 5.1 / 8.7 | same |
| code-prompt, string, number on code-bg | 7.0 / 8.4 / 8.4 | same |
| artwork: wordmark / tagline / kicker on brand-field | 16.6 / 11.4 / 7.0 | same |
| artwork: endorsement, copyright, mono line on brand-field | 7.0 | same |

Every text pair is at least 4.5:1. Rose and danger are 1.0:1 in both themes, so the two are never told apart by color alone.

## Files

| File | Use |
|---|---|
| `banner.svg` | README hero, 1280x320, own near-black ground so it reads on light and dark themes. |
| `social-card.svg` | Repository social preview, 1280x640. GitHub needs PNG or JPG under 1 MB: export at 1280x640 and upload by hand under Settings, Social preview. |
| `mark-solid.svg`, `mark-line.svg`, `wordmark.svg` | Sources; they fill with `currentColor`, so in an `<img>` they render black. |
| `icon.svg` | Avatars and the plugin icon: rose mark on near-black, 22% radius, mark at 62%. |
| `favicon.svg` | 16-32 px: mark at 84%, wider cuts. |

Banner and social card carry the endorsement under the wordmark and the copyright line at the bottom right. All artwork text is outlined; nothing depends on installed fonts.

## Clear space and never

- Clear space equals the datum gap on every side. Minimum solid mark 16 px (use `favicon.svg` there); minimum lockup 120 px wide.
- Never rotate, stretch or outline the solid mark; close the fold or the eye; add whiskers, legs or a tail; use gradients; set the name in another face or with a capital M.
