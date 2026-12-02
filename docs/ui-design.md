# UI design references and decisions

Reviewed on 2026-12-02. The internal reference register retains SHA-256 content digests for the design skill texts. This release records their URLs and applied decisions rather than redistributing the texts.

- Anthropic frontend-design: subject-specific typography, quiet visual hierarchy, readable line lengths and deliberate layout. Original native HTML/JS components retain the project stack.
- Vercel Web Interface Guidelines: semantic buttons, labels, visible focus, reduced-motion behavior, responsive overflow checks and status announcements.
- Anthropic web-artifacts-builder: considered its artifact separation and visual guidance. Its React bootstrap and bundling workflow are not used because this is an existing FastAPI application.
- Deep Agents UI and Agent Chat UI: task history, real tool messages and expandable work products.
- assistant-ui: readable conversation hierarchy and accessible interaction patterns; its React components are not installed.
- OpenHands: separate research thread and workspace.
- AG-UI: reviewed event categories; the existing persisted SSE implementation remains.

The central thread keeps concise findings and artifact cards. Detailed documents open in a collapsible right pane; original evidence remains in its own modal sidebar. Historical tasks can be searched. Four finite follow-ups read the saved report without new model calls. The scoped revision form calls a real budgeted backend for one article or website draft; it disables duplicate submission while pending and displays errors. Arbitrary agent conversation is not simulated.

No third-party scripts were executed and no brand assets or component code were copied. See THIRD_PARTY_NOTICES.md for source links. All shipped screenshots and the GIF are actual interactions with the explicitly synthetic demo.
