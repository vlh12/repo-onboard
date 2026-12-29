"use strict";

class DiagramViewport {
  constructor(viewport, board, { zoomIn, zoomOut, fit, level }) {
    this.viewport = viewport;
    this.board = board;
    this.zoomIn = zoomIn;
    this.zoomOut = zoomOut;
    this.level = level;
    this.scale = 1;
    this.x = 0;
    this.y = 0;
    this.fitted = true;
    this.pointers = new Map();

    zoomIn.addEventListener("click", () => this.zoom(1.2));
    zoomOut.addEventListener("click", () => this.zoom(1 / 1.2));
    fit.addEventListener("click", () => this.fit());
    viewport.addEventListener("pointerdown", (event) => this.startPan(event));
    viewport.addEventListener("pointermove", (event) => this.movePan(event));
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) {
      viewport.addEventListener(name, (event) => this.endPan(event));
    }
    viewport.addEventListener("wheel", (event) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      this.zoom(event.deltaY < 0 ? 1.12 : 1 / 1.12, this.pointerPoint(event));
    }, { passive: false });
    viewport.addEventListener("keydown", (event) => this.handleKeys(event));
    viewport.addEventListener("focusin", (event) => {
      if (this.board.contains(event.target) && event.target.matches(":focus-visible")) {
        this.reveal(event.target);
      }
    });
    new ResizeObserver(() => {
      if (this.fitted) this.fit();
      else this.apply();
    }).observe(viewport);
  }

  pointerPoint(event) {
    const box = this.viewport.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  }

  get center() {
    return { x: this.viewport.clientWidth / 2, y: this.viewport.clientHeight / 2 };
  }

  fit() {
    const { clientWidth, clientHeight } = this.viewport;
    if (!clientWidth || !clientHeight || !this.board.offsetWidth || !this.board.offsetHeight) return;
    this.fitted = true;
    this.scale = Math.min(1, (clientWidth - 24) / this.board.offsetWidth,
      (clientHeight - 24) / this.board.offsetHeight);
    this.x = (clientWidth - this.board.offsetWidth * this.scale) / 2;
    this.y = (clientHeight - this.board.offsetHeight * this.scale) / 2;
    this.apply();
  }

  apply() {
    const { clientWidth, clientHeight } = this.viewport;
    if (!clientWidth || !clientHeight) return;
    const limit = (position, viewportSize, boardSize) => {
      const visible = Math.min(48, boardSize, viewportSize);
      return Math.max(visible - boardSize, Math.min(viewportSize - visible, position));
    };
    this.x = limit(this.x, clientWidth, this.board.offsetWidth * this.scale);
    this.y = limit(this.y, clientHeight, this.board.offsetHeight * this.scale);
    this.board.style.transform = "translate(" + this.x + "px," + this.y + "px) scale(" + this.scale + ")";
    this.level.textContent = Math.round(this.scale * 100) + "%";
    this.zoomIn.disabled = this.scale >= 3;
    this.zoomOut.disabled = this.scale <= 0.15;
  }

  zoom(factor, origin = this.center, destination = origin) {
    const scale = Math.max(Math.min(0.15, this.scale), Math.min(3, this.scale * factor));
    const ratio = scale / this.scale;
    this.fitted = false;
    this.x = destination.x - (origin.x - this.x) * ratio;
    this.y = destination.y - (origin.y - this.y) * ratio;
    this.scale = scale;
    this.apply();
  }

  startPan(event) {
    if (event.button !== 0 || this.pointers.size >= 2 || event.target.closest("button, a")) return;
    this.viewport.setPointerCapture(event.pointerId);
    this.pointers.set(event.pointerId, this.pointerPoint(event));
    this.viewport.dataset.panning = "true";
  }

  gesture() {
    const [first, second] = this.pointers.values();
    if (!second) return { point: first, distance: 1 };
    return {
      point: { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2 },
      distance: Math.max(1, Math.hypot(first.x - second.x, first.y - second.y)),
    };
  }

  movePan(event) {
    if (!this.pointers.has(event.pointerId)) return;
    const before = this.gesture();
    this.pointers.set(event.pointerId, this.pointerPoint(event));
    const after = this.gesture();
    this.zoom(after.distance / before.distance, before.point, after.point);
  }

  endPan(event) {
    this.pointers.delete(event.pointerId);
    if (this.pointers.size === 0) delete this.viewport.dataset.panning;
  }

  reveal(element) {
    const frame = this.viewport.getBoundingClientRect();
    const item = element.getBoundingClientRect();
    const horizontal = item.left < frame.left ? frame.left - item.left + 12
      : Math.min(0, frame.right - item.right - 12);
    const vertical = item.top < frame.top ? frame.top - item.top + 12
      : Math.min(0, frame.bottom - item.bottom - 12);
    if (!horizontal && !vertical) return;
    this.fitted = false;
    this.x += horizontal;
    this.y += vertical;
    this.apply();
  }

  handleKeys(event) {
    if (event.target !== this.viewport) return;
    const directions = { ArrowLeft: [-40, 0], ArrowRight: [40, 0], ArrowUp: [0, -40], ArrowDown: [0, 40] };
    if (Object.hasOwn(directions, event.key)) {
      const [dx, dy] = directions[event.key];
      this.fitted = false;
      this.x += dx;
      this.y += dy;
      this.apply();
    } else if (event.key === "+" || event.key === "=") this.zoom(1.2);
    else if (event.key === "-") this.zoom(1 / 1.2);
    else if (event.key === "Home") this.fit();
    else return;
    event.preventDefault();
  }
}
