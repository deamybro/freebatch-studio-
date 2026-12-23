# FreeBatch Studio UI & Engineering Rules

## Built-In Peak UI Design Rule

Whenever creating, updating, or polishing any frontend view, template, component, or CSS in this workspace, read and apply the `peak-ui-design` skill (`C:\Users\user\.gemini\config\skills\peak-ui-design\SKILL.md`):

1. **Reference Before Styling**: Inspect live peak-craft UI references (`21st.dev`, `ui.shadcn.com`, `uiverse.io`, `mobbin.com`) matched to the layout you are building, extracting concrete surface tokens, translucent hairline border values, contrast rules, spacing rhythm, and layout geometry.
2. **Cohesive Studio Design Tokens**: Maintain the studio neutral dark hierarchy (`#09090b` canvas, `#111115` rail/panel, `#16161b` elevated card, `rgba(255, 255, 255, 0.09)` hairline borders, crisp light primary actions + electric blue `#3b82f6` focus/active accents, and `tabular-nums` for numbers/durations). Never reintroduce oversized noisy gradient hero banners or murky color overrides.
3. **Preserve DOM & JS Contracts**: Keep all existing template element `id`, `name`, `data-*` attributes, ARIA states, `[hidden]` behavior, and client-side JS hooks intact when restructuring or restyling templates.
4. **Live Browser Visual Verification**: Render modified views in a live browser (`1440x900` desktop + narrow/mobile check) and inspect screenshots before considering UI work complete.
