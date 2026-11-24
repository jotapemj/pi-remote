/**
 * send_file: the agent hands files to the user in the chat.
 *
 * Loaded by pi remote with `pi -e`. The tool only checks the paths and returns
 * them in `details`; it never reads the files. pi remote sees the call, serves
 * each file from where it is (with Range, so audio can seek) and paints it as
 * a card: audio and video play, PDFs and images open, anything else downloads.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

const MAX_FILES = 10;

interface Sent {
	path: string;
	name: string;
	size: number;
}

function human(n: number): string {
	if (n < 1024) return `${n} B`;
	if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
	if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`;
	return `${(n / 1024 / 1024 / 1024).toFixed(1)} GB`;
}

export default function sendFile(pi: ExtensionAPI) {
	pi.registerTool({
		name: "send_file",
		label: "Send file",
		description:
			"Show one or more files to the user in the chat, as cards they can open on their " +
			"phone: audio and video play, PDFs and images open, anything else downloads. Use it " +
			"when the user asks you to send, share, pass or show them a file (e.g. 'send me the " +
			"mp3', 'pass me the PDF'). Give the paths; the tool does not read the files, so do " +
			"not read them first. Paths are relative to the project folder or absolute.",
		parameters: Type.Object({
			paths: Type.Array(Type.String({ description: "File path, relative to the project or absolute" }), {
				description: `1 to ${MAX_FILES} files`,
			}),
		}),
		async execute(_id, params, _signal, _u, ctx) {
			const asked = ((params.paths as string[]) || []).map((p) => String(p || "").trim()).filter(Boolean);
			if (!asked.length) return { content: [{ type: "text" as const, text: "Error: no paths given" }], details: { files: [] } };
			const files: Sent[] = [];
			const bad: string[] = [];
			for (const p of asked.slice(0, MAX_FILES)) {
				const abs = path.resolve(ctx.cwd, p.startsWith("~") ? path.join(os.homedir(), p.slice(1)) : p);
				try {
					const st = fs.statSync(abs);
					if (!st.isFile()) bad.push(`${p} (not a file)`);
					else files.push({ path: fs.realpathSync(abs), name: path.basename(abs), size: st.size });
				} catch {
					bad.push(`${p} (not found)`);
				}
			}
			const lines: string[] = [];
			if (files.length)
				lines.push(`Shown to the user in the chat: ${files.map((f) => `${f.name} (${human(f.size)})`).join(", ")}.`);
			if (bad.length) lines.push(`Could not send: ${bad.join(", ")}.`);
			if (asked.length > MAX_FILES) lines.push(`Only the first ${MAX_FILES} were sent.`);
			return { content: [{ type: "text" as const, text: lines.join("\n") }], details: { files } };
		},
	});
}
