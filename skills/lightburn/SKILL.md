---
name: lightburn
description: Use when reading, previewing, comparing, editing or generating LightBurn laser projects (.lbrn/.lbrn2), including galvo 3D-slice coins from depth maps and material test grids. Drives the lightburn-mcp server tools safely.
---

# LightBurn projects via lightburn-mcp

Tools come from the `lightburn` MCP server (`lightburn-mcp`). The CLI `lbrn` mirrors them if MCP isn't available.

## When to use
- The user mentions a `.lbrn` / `.lbrn2` file, LightBurn layers or cut settings, a depth map for a coin or relief, or a material/power/frequency test.
- Prefer editing the user's actual LightBurn project over handing them an SVG to import. Layer settings, masks and jig positions survive.

## Workflow
1. **Look before touching.** `lbrn_inspect` the file, and `lbrn_render` it to see what's there. When the user names a folder, `lbrn_list` it (newest first) and confirm which file they mean if it's ambiguous.
2. **Never overwrite by default.** Write to a new `output_path` (e.g. `Side1_v3.lbrn2`). Use `overwrite=true` only when the user asks; it leaves a timestamped `.bak`.
3. **Verify every write.** Render the output and actually look at it: placement, crop, labels, orientation. Report what you checked.
4. **State limits honestly.** Previews approximate the burn. Generated files should be opened in LightBurn and framed before burning. Never present settings as guaranteed.

## Depth map → coin (`lbrn_coin_from_depthmap`)
- Replaces: import the depth map, image-mask it to a circle, apply the mask, scale, move onto the jig.
- `template` = the user's own jig project when they have one. Ask once, then reuse it. It supplies the 3D-slice layer and the jig circle (a locked ellipse). The bundled default is a generic 35 mm jig.
- `crop='rim'` (default) trims the bright outer rim at its inner edge. `'edge'` keeps the whole disc. `inset_px` trims deeper; `radius_px` overrides.
- Read the returned report: if `crop.method` says `edge (no rim found)`, or `detected.roundness` is well below ~0.95, the detection may be off. Show the preview and ask.
- Check the preview: the coin centred in the jig circle, nothing important clipped.

## Material tests (`lbrn_material_test`)
- One layer per cell (LightBurn settings are per layer), so 29 cells max. Labels go on layer 29.
- Build the grid **around a known-good recipe** from the user's own files (`lbrn_inspect` a project that burns well) and vary two parameters, holding the rest in `base`.
- Pass `template=` a recent project of theirs so the device name and optimisation preferences match.
- Galvo keys: `maxPower` (%), `speed` (mm/s), `frequency` (Hz), `QPulseWidth` (ns, MOPA), `interval` (mm line spacing), `numPasses`, `crossHatch`, `anglePerPass`, `autoRotate`, `angle`. Image layers add `ditherMode` (e.g. `3dslice`) and `dpi`.

## Editing
- `lbrn_set_layer`: keys are LightBurn's XML names (above). `hide`/`doOutput` take 0/1. A file can hold two CutSettings with the same index, an Image layer plus a hidden Cut twin for its mask shape; inspect before assuming.
- `lbrn_replace_image`: swaps the pixels of a new depth-map iteration into an existing project, keeping its position, rotation and mask. `keep='width'` holds the physical width.
- `lbrn_add_text`: text becomes curves. Existing LightBurn Text objects can't be edited safely (their stored outlines would go stale).

## Format gotchas (if hand-editing XML; read `lbrn_format_notes` first)
- mm, Y-up. `XForm a b c d e f`: x' = a·x + c·y + e, y' = b·x + d·y + f.
- Bitmap `Data` is a base64 PNG stored **bottom-up**. `W`/`H` are native size at 96 dpi. A Bitmap with no `Data` reuses an earlier one with the same `File`.
- Paths reuse earlier `VertList`/`PrimList` by `VertID`/`PrimID`, so deleting the first shape of a shared pair breaks the others.
- Image masks: Bitmap `MaskID` → the shape with that `ShapeID` (and `UsedByID` = the bitmap's `ShapeID`).

## Safety
- Cosmetic and art engraving only. Treat laser settings as starting points that need a test burn.
- Remind the user to frame first and check focus/height for real jobs.
