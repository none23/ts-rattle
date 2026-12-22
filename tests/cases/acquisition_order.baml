// The loader runs root files and Programs concurrently. Pause the releasing
// callback until the fixture's second claim on shared.ts exists. Of the two
// input files, only shared.ts was present in the original Program.
function await_candidate(callback: PausedCallback, raw: root.options.OptionValue) -> void {
    if (root.api.text(root.api.object(raw).value(b"moduleName")) == b"first") { return; }
    for (let attempt = 0; attempt < 5000; attempt += 1) {
        if (callback.completed_program) {
            // The two-Program cases also need the first factory to have closed.
            if (callback.first_context != 0n) {
                let closed = { root.api.module_context(callback.owner.module_state, callback.first_context); false }
                    catch (error) { baml.errors.InvalidArgument => true };
                if (closed) { return; }
            }
        } else {
            let entries = callback.owner.parse_cache.entries;
            for (let key in entries.keys().collect()) {
                let entry = entries.get(key);
                if (entry != null && entry.references > 1) { return; }
            }
        }
        baml.sys.sleep(baml.time.Duration.from_milliseconds(1));
    }
    baml.sys.panic("Timed out waiting for the candidate Program to acquire shared.ts")
}
