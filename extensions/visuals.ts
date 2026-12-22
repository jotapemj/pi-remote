/**
 * visuals: one prompt line so the agent can answer with drawings.
 *
 * Loaded by pi remote with `pi -e` only when the Visuals switch is on. It
 * registers no tool: it adds a single guideline to the system prompt, and pi
 * remote paints each fenced ```svg block as a drawing in the chat.
 * Guidelines are diffed by pi, so the cached prompt prefix stays valid.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const LINE =
	"When a layout, diagram or schematic explains better than words, draw it as a " +
	"fenced ```svg block: inline SVG with a viewBox, no scripts, no images, no links. " +
	"Leave the background transparent and use currentColor for lines and text, " +
	"so it fits light and dark themes.";

export default function visuals(pi: ExtensionAPI) {
	pi.on("before_agent_start", async (event) => {
		const g = event.systemPromptOptions.promptGuidelines;
		if (!g.includes(LINE)) g.push(LINE);
	});
}
