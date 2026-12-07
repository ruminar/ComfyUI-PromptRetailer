import { app } from "../../scripts/app.js";

app.registerExtension({
    name: "PromptRetailer.Diagnostics",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (!["PromptRetailerEngine", "PromptRetailerSelector"].includes(nodeData.name)) return;
        const previous = nodeType.prototype.onExecuted;
        nodeType.prototype.onExecuted = function (output) {
            previous?.apply(this, arguments);
            const status = output?.prompt_retailer_status?.[0] ?? "";
            let widget = this.widgets?.find((entry) => entry.name === "Runtime diagnostics");
            if (!widget && status) {
                widget = this.addWidget("text", "Runtime diagnostics", "", () => {}, { serialize: false });
                widget.serialize = false;
            }
            if (!widget) return;
            let message = status;
            try {
                message = JSON.parse(status).diagnostics.map(({ code, categories }) =>
                    categories?.length ? `${code} (${categories.join(", ")})` : code
                ).join(" · ");
            } catch {
                // Selector diagnostics are plain text.
            }
            widget.value = message || "OK";
            this.setDirtyCanvas?.(true, true);
        };
    },
});
