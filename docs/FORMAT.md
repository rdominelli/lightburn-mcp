# LightBurn project format: working notes

Verified against 103 real galvo coin projects (LightBurn 1.7.08, 2.1.03, 2.1.04; B4 MOPA, ComMarker B4-30, JCZFiber).
"Verified" = rendered output matches LightBurn's embedded thumbnail, and load→save is c14n-identical.
Generated files (coins, test grids) have been opened successfully in LightBurn 1.7.

## Container
- XML, root `<LightBurnProject AppVersion DeviceName FormatVersion(0=.lbrn,1=.lbrn2) MaterialHeight MirrorX MirrorY [AskForSendName]>`.
- Children in order: `Thumbnail Source=base64 PNG` (wireframe, hidden layers omitted), `VariableText`, `UIPrefs`,
  `CutSetting`/`CutSetting_Img`*, `Shape`*, `Notes ShowOnLoad Notes`.
- Header LightBurn writes: `<?xml version="1.0" encoding="UTF-8"?>`, 4-space indent.

## Layers
- `<CutSetting type="Cut|Scan|Tool">` / `<CutSetting_Img type="Image">`; children `<key Value="…"/>`.
- index 0–29 = C00–C29; 30/31 = T1/T2 tool layers. Shapes reference via `CutIndex`.
- Galvo keys seen: maxPower maxPower2 minPower speed frequency QPulseWidth numPasses interval angle anglePerPass
  crossHatch autoRotate bidir overscan floodFill priority doOutput hide subname ditherMode(3dslice…) dpi
  cleanupPass JumpSpeed dotTime PPI perfLen perfSkip tabCount tabCountMax frame globalRepeat.
- `<SubLayer type="Scan" index="1">` nested inside a CutSetting = extra pass (e.g. 3D-slice cleanup), same `<key Value>` children.
- Settings are per layer: a material test needs one layer per cell (max 29 + label layer).

## Geometry
- Units mm, **Y-up**. `<XForm>a b c d e f</XForm>`: x' = a·x + c·y + e, y' = b·x + d·y + f. Groups compose parent∘child.
- Rect W H Cr and Ellipse Rx Ry are centred on the XForm origin.
- Path, .lbrn2: `<VertList>` = `V x y` + optional `c0x c0y` (out handle) `c1x c1y` (in handle).
  `c0x1` with no `c0y` = no handle. Otherwise a missing x/y component = the vertex's own coordinate.
  A rare `S` after a vertex's data is some node flag (6 occurrences, preserved untouched).
- `<PrimList>` = `L a b` / `B a b` (bezier uses verts[a].c0, verts[b].c1); or `LineClosed`/`LineOpen`.
  New subpath whenever a prim's start ≠ previous end.
- **Sharing:** `VertID`/`PrimID` register lists. A later Path with the same ID and no list reuses it.
  Very common: 14.5k/19k paths carry their own VertList but reuse a PrimList by PrimID (same topology).
  IDs are optional on write (we omit them).
- Path, .lbrn legacy: `<V vx vy c0x c0y c1x c1y/>` + `<P T="L|B" p0 p1/>`.
- Text: `Str Font(Qt font string) H LS LnS Ah Av Weld HasBackupPath`; `<BackupPath Type="Path">` holds
  LightBurn's own outlines with its own XForm (render that; no font needed).

## Bitmaps
- `Shape Type="Bitmap" W H` = native size in mm **at 96 dpi** (px·25.4/96); XForm scales/rotates. Centred.
- `Data` = base64 PNG stored **bottom-up** (vertically flipped vs. the source file).
- A Bitmap with no `Data` reuses the pixels of an earlier Bitmap with the same `File` (copy-paste duplicates).
- Masking: Bitmap `ShapeID=n MaskID=m` → clipped by the shape whose `ShapeID=m UsedByID=n` (usually an Ellipse).
- Adjustments: Gamma Contrast Brightness EnhanceAmount EnhanceRadius EnhanceDenoise; SourceHash.
