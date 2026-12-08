// Page helpers shared by the on-demand card (content.js) and live checking (live.js).
(function () {
  const TEXT_INPUT_TYPES = new Set(["", "text", "search", "email", "url"]);

  function editableRoot(node) {
    if (!node || node.nodeType !== 1) return null;
    if (node.tagName === "TEXTAREA") return node.disabled || node.readOnly ? null : node;
    if (node.tagName === "INPUT") {
      const t = (node.getAttribute("type") || "").toLowerCase();
      return TEXT_INPUT_TYPES.has(t) && !node.disabled && !node.readOnly ? node : null;
    }
    if (node.isContentEditable) {
      let el = node;
      while (el.parentElement && el.parentElement.isContentEditable) el = el.parentElement;
      return el;
    }
    return null;
  }

  function deepActiveElement() {
    let a = document.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
    return a;
  }

  const isTextControl = (el) => el.tagName === "TEXTAREA" || el.tagName === "INPUT";

  function setNativeValue(el, value) {
    const proto = el.tagName === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, "value").set.call(el, value);
  }

  /**
   * Replace target text in the page the way typing would, so the site's editor and undo (Ctrl+Z) see it.
   * target: {kind:"control", el, start, end, text} or {kind:"rich", el, range}. Returns false if it couldn't.
   */
  function applyText(target, newText) {
    const el = target.el;
    if (!el.isConnected) return false;
    if (target.kind === "control") {
      let { start, end } = target;
      const v = el.value;
      if (v.slice(start, end) !== target.text) { // the field changed meanwhile
        const idx = v.indexOf(target.text);
        if (idx < 0) return false;
        start = idx; end = idx + target.text.length;
      }
      el.focus();
      el.setSelectionRange(start, end);
      // execCommand keeps the native undo stack and works with React/Vue-controlled inputs.
      let ok = false;
      try { ok = document.execCommand("insertText", false, newText); } catch (e) { ok = false; }
      if (!ok || el.value.slice(start, start + newText.length) !== newText) {
        setNativeValue(el, v.slice(0, start) + newText + v.slice(end));
        el.setSelectionRange(start + newText.length, start + newText.length);
        el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertReplacementText", data: newText }));
      }
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return true;
    }
    el.focus();
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(target.range);
    let ok = false;
    try { ok = document.execCommand("insertText", false, newText); } catch (e) { ok = false; }
    if (!ok) {
      target.range.deleteContents();
      target.range.insertNode(document.createTextNode(newText));
      el.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertReplacementText", data: newText }));
    }
    return true;
  }

  globalThis.WA_DOM = { editableRoot, deepActiveElement, isTextControl, setNativeValue, applyText };
})();
