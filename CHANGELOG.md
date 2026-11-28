# Changelog

## 0.1.0 (unreleased)
- Reader for `.lbrn` (legacy) and `.lbrn2`, including shared Vert/Prim lists, Text BackupPath, groups, bitmaps (bottom-up, data-less reuse) and image masks.
- Cairo preview renderer (fill / wire).
- Edits: layer settings, image swap, text-as-curves. In-place XML editing preserves unknown content.
- Generators: material-test grid; depth map → masked, jig-centred 3D-slice coin project.
- Coin images are pixel-snapped so placed size and centre are exact (no sub-pixel drift); float32 noise like `17.499998` is snapped on write.
- MCP server (10 tools) and `lbrn` CLI. Agent skill in `skills/lightburn/`.
