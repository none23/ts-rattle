// Exact pinned Native hover response for an unknown preferred markup string.
function custom_markup_case() -> HoverCase throws never {
    HoverCase { label: "custom preferred markup kind", offset: 318, markdown: false, visual_studio: false, expected_json: "{\"contents\":{\"kind\":\"custom\",\"value\":\"function greet(person: Person): stringBuild a greeting.\\n\\n@param `person` — the person to greet\\n\\n@returns — a friendly message\\n\\n@example — Usage\\n```tsx\\ngreet({ name: \\\"Ada\\\" })\\n```\\n\\n\\n@see — Person\\n\\n@throws — {Error} if missing\"},\"range\":{\"start\":{\"line\":10,\"character\":16},\"end\":{\"line\":10,\"character\":21}}}" }
}
