"use strict";

// "Save picture": the views as they are, drawn again at the size asked for, as a PNG that the browser downloads.
// Nothing is written by the viewer itself.

function createPictureSaver({viewer, compare, colorBar}) {
  // `compare` has the viewer beside the first one, if there is one, and the name of its scan.
  const get = id => document.getElementById(id);
  const button = get("save-picture"), popup = get("save-picture-options");
  const preview = get("save-picture-preview"), save = get("save-picture-save");
  const note = get("save-picture-note"), problem = get("save-picture-problem");
  const options = {letters: get("save-picture-letters"), crosshairs: get("save-picture-crosshairs"),
    bar: get("save-picture-bar")};
  const sizes = Array.from(popup.querySelectorAll("[data-size]"));
  const strip = 92, most = 8192;
  // The size that was asked for, and the one in use: the largest size up to it that can be made.
  let wanted = 2, size = 2;
  // The smallest size that the browser could not make since the popup opened.
  let refused = Infinity;
  // Whether this code is drawing the viewers itself, has a new preview due, or waits for a PNG.
  let composing = false, due = false, saving = false;

  const views = () => [viewer, compare.viewer].filter(Boolean);
  const overlayOf = of => get(of === viewer ? "slice-crosshairs" : "slice-crosshairs-compare");
  const nameOf = of => get(of === viewer ? "view-name" : "compare-name");
  const isOpen = () => popup.matches(":popover-open");

  function fits(scale) {
    // A graphics card draws up to a largest size, and a browser keeps a canvas up to a largest area.
    if (scale >= refused) return false;
    const limit = Math.min(most, viewer.gl.getParameter(viewer.gl.MAX_RENDERBUFFER_SIZE));
    return views().every(of => Math.max(of.canvas.clientWidth, of.canvas.clientHeight) * scale <= limit);
  }

  function measure(scale) {
    // The picture's parts at `scale` times their size on the page: each viewer, a line between two, the color bar.
    const widths = views().map(of => Math.round(of.canvas.clientWidth * scale));
    const gap = widths.length > 1 ? Math.max(1, Math.round(2 * scale)) : 0;
    const bar = options.bar.checked && colorBar.available ? Math.round(strip * scale) : 0;
    return {widths, gap, bar, height: Math.round(viewer.canvas.clientHeight * scale),
      width: widths.reduce((sum, width) => sum + width, 0) + gap * (widths.length - 1) + bar};
  }

  function compose(scale) {
    // Draw each viewer at its size in the picture, and copy it before the browser shows anything.
    // Throws if the browser does not make a canvas of that size.
    const shown = views();
    const {widths, gap, bar, height, width} = measure(scale);
    const picture = document.createElement("canvas");
    picture.width = width;
    picture.height = height;
    const context = picture.getContext("2d");
    if (!context) throw new Error("No canvas of " + width + " × " + height + " pixels.");
    context.fillStyle = "#000";
    context.fillRect(0, 0, picture.width, picture.height);
    let left = 0;
    composing = true;
    try {
      shown.forEach((of, index) => {
        const canvas = of.canvas, kept = [canvas.width, canvas.height];
        of.annotations = {letters: options.letters.checked, crosshairs: options.crosshairs.checked};
        try {
          canvas.width = widths[index];
          canvas.height = height;
          // A browser that cannot draw this large draws smaller, and the picture would show a part of the view.
          if (of.gl.drawingBufferWidth !== canvas.width || of.gl.drawingBufferHeight !== canvas.height) {
            throw new Error("No drawing of " + canvas.width + " × " + canvas.height + " pixels.");
          }
          of.drawScene();
          context.drawImage(canvas, left, 0);
          context.drawImage(overlayOf(of), left, 0);
        } finally {
          of.annotations = null;
          [canvas.width, canvas.height] = kept;
          of.drawScene();
        }
        if (shown.length > 1) {
          // Which scan is which, as on the page.
          const label = nameOf(of).textContent;
          context.font = "600 " + 12 * scale + "px system-ui, sans-serif";
          context.textBaseline = "middle";
          const wide = Math.min(context.measureText(label).width, widths[index] - 32 * scale);
          context.fillStyle = "#131b30";
          context.fillRect(left + 8 * scale, 6 * scale, wide + 16 * scale, 20 * scale);
          context.fillStyle = "#e4eaf7";
          context.fillText(label, left + 16 * scale, 16 * scale, wide);
          if (index) {
            context.fillStyle = "#34436a";
            context.fillRect(left - gap, 0, gap, height);
          }
        }
        left += widths[index] + gap;
      });
    } finally {
      composing = false;
    }
    if (bar) colorBar.paint(context, picture.width - bar, 0, bar, height, scale, options.crosshairs.checked);
    return picture;
  }

  function show() {
    // The popup as the page is now: where the button is, the sizes that can be made, and the picture itself, small.
    const anchor = button.getBoundingClientRect();
    popup.style.top = anchor.bottom + 4 + "px";
    popup.style.right = Math.max(4, window.innerWidth - anchor.right) + "px";
    for (const of of views()) follow(of);
    const scales = sizes.map(choice => Number(choice.dataset.size));
    // The page's own size is always offered: that is what the page draws anyway.
    size = Math.max(1, ...scales.filter(scale => scale <= wanted && fits(scale)));
    const held = sizes.find(choice => choice === document.activeElement);
    for (const choice of sizes) {
      const scale = Number(choice.dataset.size);
      choice.disabled = scale > 1 && !fits(scale);
      choice.setAttribute("aria-pressed", String(scale === size));
    }
    // A size button that had the focus and can no longer be used hands it to the one in use.
    if (held?.disabled) sizes.find(choice => Number(choice.dataset.size) === size).focus();
    options.bar.disabled = !colorBar.available;
    const small = compose(Math.min(1, 520 / measure(1).width));
    preview.width = small.width;
    preview.height = small.height;
    preview.getContext("2d").drawImage(small, 0, 0);
    const {width, height} = measure(size);
    note.textContent = width + " × " + height + " pixels";
  }

  function tell(text) {
    problem.textContent = text;
    problem.hidden = !text;
  }

  function chosen() {
    tell("");
    show();
  }

  function failed() {
    // The browser did not make the picture. Sizes this large are not offered again while the popup is open.
    const was = size;
    refused = size;
    show();
    tell(was > 1 ? "The browser could not make a picture this large. " + size + "× is selected now."
      : "The browser could not make this picture.");
  }

  const followed = new WeakSet();
  function follow(of) {
    // Whatever a viewer draws while the popup is open is in the preview a moment later, with the sizes that fit by then.
    if (followed.has(of)) return;
    followed.add(of);
    const draw = of.drawScene;
    of.drawScene = (...args) => {
      const result = draw(...args);
      if (of === viewer) {
        // There is a picture to save once the viewer shows something.
        button.disabled = !viewer.volumes.length;
        if (button.disabled && isOpen()) popup.hidePopover();
      }
      if (!composing && !due && isOpen()) {
        due = true;
        requestAnimationFrame(() => {
          due = false;
          if (isOpen() && viewer.volumes.length) show();
        });
      }
      return result;
    };
  }
  follow(viewer);

  popup.addEventListener("beforetoggle", event => {
    if (event.newState !== "open") return;
    options.crosshairs.checked = get("results-crosshairs").checked;
    options.bar.checked = colorBar.on;
    refused = Infinity;
    chosen();
  });
  popup.addEventListener("toggle", event => button.setAttribute("aria-expanded", String(event.newState === "open")));
  for (const option of Object.values(options)) option.addEventListener("change", chosen);
  for (const choice of sizes) {
    choice.addEventListener("click", () => {
      wanted = Number(choice.dataset.size);
      chosen();
    });
  }

  function fileName() {
    // Named after what the header and the second viewer call their scans, which blind mode has replaced.
    const stem = text => text.replace(/\.(nii(\.gz)?|nrrd)$/i, "").replace(/[^\w.-]+/g, "_").replace(/^[._]+|[._]+$/g, "");
    const names = [get("image-name").textContent, compare.name].map(stem);
    return "radiomicviz-" + (names.filter(Boolean).join("_and_") || "view") + ".png";
  }

  save.addEventListener("click", () => {
    // One picture for one press, however long the browser takes to pack it.
    if (saving) return;
    // The window may have grown since the sizes were last checked.
    const asked = size;
    chosen();
    if (size !== asked) return tell("The window changed, and so did the size. Save again to use " + size + "×.");
    const name = fileName();
    let picture;
    try {
      picture = compose(size);
    } catch (error) {
      return failed();
    }
    saving = true;
    picture.toBlob(blob => {
      saving = false;
      if (!blob) return failed();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = name;
      link.click();
      // The download has its own copy by the next turn.
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      if (!isOpen()) return;
      popup.hidePopover();
      button.focus();
    }, "image/png");
  });
}
