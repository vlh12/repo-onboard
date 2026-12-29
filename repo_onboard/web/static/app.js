"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("analyze-form");
const status = byId("status");
const reportPanel = byId("report");
const endpointPicker = byId("endpoint");
const columns = byId("columns");
const graph = byId("graph");
const edges = byId("edges");
const sourceDialog = byId("source-dialog");
const nodes = new Map();
let currentReport;
let currentEndpoint;
let lastRepository;
let sourceRequest = 0;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function setStatus(message, error = false) {
  status.textContent = message;
  status.dataset.error = String(error);
}

async function readJson(url, options, timeout = 230_000) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(timeout) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "The request could not be completed.");
  return data;
}

async function showSource(path, line, repository, commit) {
  const request = ++sourceRequest;
  byId("source-title").textContent = path;
  byId("source-note").hidden = true;
  byId("source-text").textContent = "Loading source…";
  if (!sourceDialog.open) sourceDialog.showModal();
  try {
    const { text, truncated } = repository
      ? await readJson("/api/source", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repository_url: repository, commit, path }),
      })
      : await readJson("/api/demo/source/" + encodeURIComponent(path));
    if (request !== sourceRequest || !sourceDialog.open) return;
    const content = byId("source-text");
    byId("source-note").textContent = "Preview begins at the start of the file and is limited to 24,000 characters.";
    byId("source-note").hidden = !truncated;
    content.replaceChildren(...text.split("\n").map((value, index) => {
      const number = index + 1;
      return element("span", number + "  " + value, number === line ? "highlight-line" : "plain-line");
    }));
    content.querySelector(".highlight-line")?.scrollIntoView({ block: "nearest" });
  } catch (error) {
    if (request === sourceRequest) byId("source-text").textContent = error.message;
  }
}

function sourceControl(path, line, label = path, className = "source-link") {
  const { commit, source_url: sourceUrl, source_style: style } = currentReport;
  if (commit && sourceUrl && style) {
    const anchor = element("a", label, className);
    const encodedPath = path.split("/").map(encodeURIComponent).join("/");
    const prefix = { github: "/blob/", gitlab: "/-/blob/", bitbucket: "/src/", gitea: "/src/commit/" }[style];
    anchor.href = sourceUrl + prefix + commit + "/" + encodedPath +
      (line ? (style === "bitbucket" ? "#lines-" : "#L") + line : "");
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    return anchor;
  }
  const button = element("button", label, className);
  const repository = commit ? lastRepository : undefined;
  button.type = "button";
  button.addEventListener("click", () => showSource(path, line, repository, commit));
  return button;
}

function activePaths() {
  if (!currentEndpoint) return new Set(currentReport.applications.map(({ path }) => path));
  const paths = new Set(currentEndpoint.steps.map(({ location }) => location.path));
  for (const { path } of currentReport.applications) paths.add(path);
  let changed = true;
  while (changed) {
    changed = false;
    for (const edge of currentReport.connections) {
      if (edge.relationship === "router" && paths.has(edge.target) && !paths.has(edge.source)) {
        paths.add(edge.source);
        changed = true;
      }
    }
  }
  return paths;
}

function drawConnections() {
  edges.querySelectorAll("path[data-connection]").forEach((path) => path.remove());
  if (!currentReport || reportPanel.hidden) return;
  const bounds = graph.getBoundingClientRect();
  const selected = activePaths();
  const fragment = document.createDocumentFragment();
  for (const edge of currentReport.connections) {
    if (!nodes.has(edge.source) || !nodes.has(edge.target)) continue;
    const source = nodes.get(edge.source).getBoundingClientRect();
    const target = nodes.get(edge.target).getBoundingClientRect();
    const backwards = source.left > target.left;
    const sameColumn = Math.abs(source.left - target.left) < 2;
    const x1 = (backwards ? source.left : source.right) - bounds.left;
    const x2 = (backwards || sameColumn ? target.right : target.left) - bounds.left;
    const y1 = source.top + source.height / 2 - bounds.top;
    const y2 = target.top + target.height / 2 - bounds.top;
    const control = sameColumn ? x1 + 12 : (x1 + x2) / 2;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("data-connection", "");
    path.setAttribute("d", "M " + x1 + " " + y1 + " C " + control + " " + y1 +
      ", " + control + " " + y2 + ", " + x2 + " " + y2);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", selected.has(edge.source) && selected.has(edge.target) ? "#0d604e" : "#a5b4b0");
    path.setAttribute("stroke-width", "1.5");
    path.setAttribute("marker-end", "url(#arrow)");
    if (edge.relationship === "dependency") path.setAttribute("stroke-dasharray", "3 2");
    fragment.append(path);
  }
  edges.append(fragment);
}

function renderGraph() {
  columns.replaceChildren();
  nodes.clear();
  const selected = activePaths();
  const components = currentReport.components;
  const visible = new Set([
    ...components.filter(({ path }) => selected.has(path)),
    ...components.filter(({ path }) => !selected.has(path)),
  ].slice(0, 48).map(({ path }) => path));
  const groups = [["application", "Application"], ["routes", "Routes"], ["support", "Supporting code"]];
  for (const [role, label] of groups) {
    const column = element("div", undefined, "column");
    column.append(element("h4", label));
    for (const component of components) {
      if (component.role !== role || !visible.has(component.path)) continue;
      const entry = currentReport.applications.find(({ path }) => path === component.path);
      const node = sourceControl(component.path, entry?.line, component.path, "node");
      node.classList.toggle("active", selected.has(component.path));
      column.append(node);
      nodes.set(component.path, node);
    }
    columns.append(column);
  }
  const items = currentReport.connections.filter(({ source, target }) => visible.has(source) && visible.has(target));
  byId("connections").replaceChildren(...items.map(({ source, target, relationship }) =>
    element("li", source + " → " + target + " (" + relationship + ")")
  ));
  byId("connection-details").hidden = items.length === 0;
  requestAnimationFrame(drawConnections);
}

function renderEndpoint() {
  currentEndpoint = currentReport.endpoints[Number(endpointPicker.value)];
  const endpoint = currentEndpoint;
  byId("route-picker").hidden = !endpoint;
  byId("trace-note").textContent = endpoint
    ? "Static source walkthrough. Branches and runtime behavior may vary."
    : "No supported endpoints were found in the selected source files.";
  const steps = endpoint?.steps || [];
  byId("steps").replaceChildren(...steps.map((step) => {
    const item = element("li");
    const { path, line } = step.location;
    item.append(
      element("strong", step.symbol),
      element("p", step.summary),
      element("small", step.relationship === "handler" ? "Route handler" :
        step.relationship === "dependency" ? "Injected dependency" : "Resolved call"),
      sourceControl(path, line, path + ":" + line),
    );
    return item;
  }));
  const warnings = endpoint?.warnings || [];
  byId("route-warnings").replaceChildren(...warnings.map((warning) => element("li", warning)));
  byId("route-warnings").hidden = !warnings.length;
  const reading = new Map(currentReport.applications.map((location) =>
    [location.path, { location, summary: "See where the application is created and routers are registered." }]
  ));
  for (const step of steps) {
    if (!reading.has(step.location.path)) reading.set(step.location.path, step);
  }
  byId("reading-list").replaceChildren(...Array.from(reading.values(), ({ location, summary }) => {
    const item = element("li");
    item.append(sourceControl(location.path, location.line), document.createTextNode(" — " + summary));
    return item;
  }));
  byId("reading-section").hidden = !reading.size;
  renderGraph();
}

function renderReport(report, cached) {
  currentReport = report;
  resetArchitecture();
  byId("repo-title").textContent = report.repository;
  byId("repo-description").textContent = report.description || "";
  byId("snapshot").textContent = report.commit
    ? "Commit " + report.commit.slice(0, 9) + (cached ? " · cached locally" : "")
    : "Bundled example";
  byId("readme").hidden = !report.readme_excerpt;
  byId("readme").open = false;
  byId("readme-text").textContent = report.readme_excerpt || "";
  const hasFastApi = report.applications.length > 0;
  const warnings = report.warnings.filter((warning) =>
    hasFastApi || !warning.startsWith("No module-level FastAPI application was identified")
  );
  byId("report-warnings").replaceChildren(...warnings.map((warning) => element("p", warning)));
  byId("report-warnings").hidden = warnings.length === 0;
  byId("fastapi-workspace").hidden = !hasFastApi;
  endpointPicker.replaceChildren(...report.endpoints.map((endpoint, index) => {
    const option = element("option", endpoint.method + " " + endpoint.path);
    option.value = String(index);
    return option;
  }));
  const suggested = report.endpoints.findIndex((endpoint) => endpoint.method === "POST");
  if (suggested >= 0) endpointPicker.selectedIndex = suggested;
  reportPanel.hidden = false;
  renderEndpoint();
}

async function loadReport(repository, refresh = false) {
  const controls = [byId("analyze-button"), byId("demo-button"), byId("refresh-button"), byId("repo-url")];
  controls.forEach((control) => { control.disabled = true; });
  setStatus(repository ? "Reading repository source…" : "Loading the bundled example…");
  try {
    const response = repository
      ? await readJson("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repository_url: repository, refresh }),
      })
      : await readJson("/api/demo");
    lastRepository = repository;
    renderReport(response.report, response.cached);
    byId("refresh-button").hidden = !lastRepository;
    const count = response.report.endpoints.length;
    setStatus(response.report.applications.length
      ? count + (count === 1 ? " FastAPI endpoint found." : " FastAPI endpoints found.")
      : "Repository loaded. See System architecture below.");
    if (lastRepository) generateArchitecture();
  } catch (error) {
    setStatus(error.name === "TimeoutError" ? "The analysis timed out. Try again." : error.message, true);
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  loadReport(byId("repo-url").value.trim());
});
byId("demo-button").addEventListener("click", () => loadReport(null));
byId("refresh-button").addEventListener("click", () => loadReport(lastRepository, true));
endpointPicker.addEventListener("change", renderEndpoint);
new ResizeObserver(drawConnections).observe(graph);

const architectureMap = byId("architecture-map");
const architectureEdges = byId("architecture-edges");
const architectureButton = byId("architecture-button");
const architectureStatus = byId("architecture-status");
const architectureCards = new Map();
const diagramViewport = new DiagramViewport(byId("architecture-viewport"), architectureMap, {
  zoomIn: byId("diagram-zoom-in"),
  zoomOut: byId("diagram-zoom-out"),
  fit: byId("diagram-fit"),
  level: byId("diagram-zoom-level"),
});
const architectureLayers = [
  ["entry", "Entry points"], ["application", "Application"], ["data", "Data"], ["platform", "Platform"],
];
let architectureRun = 0;
let architectureResult;
let selectedComponent;

function resetArchitecture() {
  architectureRun += 1;
  architectureResult = undefined;
  selectedComponent = undefined;
  architectureCards.clear();
  byId("architecture-result").hidden = true;
  architectureButton.disabled = false;
  architectureButton.textContent = "Generate with Ollama";
  architectureStatus.dataset.state = "ready";
  architectureStatus.textContent = "Ollama uses selected source excerpts and detected relationships.";
}

function drawArchitectureEdges() {
  architectureEdges.querySelectorAll("path[data-flow]").forEach((path) => path.remove());
  if (!architectureResult) return;
  const root = architectureMap.getBoundingClientRect();
  const scale = diagramViewport.scale;
  for (const edge of architectureResult.edges) {
    const source = architectureCards.get(edge.source)?.getBoundingClientRect();
    const target = architectureCards.get(edge.target)?.getBoundingClientRect();
    if (!source || !target) continue;
    const backwards = source.left > target.left;
    const sameColumn = Math.abs(source.left - target.left) < 2;
    const x1 = ((backwards ? source.left : source.right) - root.left) / scale;
    const x2 = ((backwards || sameColumn ? target.right : target.left) - root.left) / scale;
    const y1 = (source.top + source.height / 2 - root.top) / scale;
    const y2 = (target.top + target.height / 2 - root.top) / scale;
    const bend = sameColumn ? x1 + 11 : (x1 + x2) / 2;
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("data-flow", "");
    path.setAttribute("d", "M " + x1 + " " + y1 + " C " + bend + " " + y1 +
      ", " + bend + " " + y2 + ", " + x2 + " " + y2);
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", edge.observed ? "#287458" : "#686986");
    const connected = edge.source === selectedComponent || edge.target === selectedComponent;
    path.setAttribute("stroke-width", connected ? "2.5" : "1.5");
    path.setAttribute("opacity", connected ? "1" : ".55");
    if (!edge.observed) path.setAttribute("stroke-dasharray", "4 3");
    path.setAttribute("marker-end", "url(#architecture-arrow)");
    architectureEdges.append(path);
  }
}

function selectComponent(id, reveal = false) {
  const component = architectureResult?.nodes.find((node) => node.id === id);
  if (!component) return;
  selectedComponent = id;
  for (const [cardId, card] of architectureCards) {
    card.setAttribute("aria-pressed", String(cardId === id));
  }
  byId("component-layer").textContent = architectureLayers.find(([layer]) => layer === component.layer)?.[1];
  byId("component-title").textContent = component.title;
  byId("component-summary").textContent = component.summary;
  byId("component-files").replaceChildren(...component.files.map((file) => {
    const item = element("li");
    item.append(sourceControl(file, null));
    return item;
  }));
  const connections = architectureResult.edges.filter((edge) => edge.source === id || edge.target === id);
  byId("component-connections").replaceChildren(...connections.map((edge) => {
    const outgoing = edge.source === id;
    const peerId = outgoing ? edge.target : edge.source;
    const peer = architectureResult.nodes.find((node) => node.id === peerId);
    const item = element("li");
    const button = element("button", (outgoing ? "To " : "From ") + peer.title, "source-link");
    button.type = "button";
    button.addEventListener("click", () => selectComponent(peerId, true));
    item.append(button, element("small", edge.label + (edge.observed ? " · code link observed" : " · model interpretation")));
    return item;
  }));
  byId("component-no-connections").hidden = connections.length > 0;
  if (reveal) {
    const card = architectureCards.get(id);
    card.focus({ preventScroll: true });
    diagramViewport.reveal(card);
  }
  requestAnimationFrame(drawArchitectureEdges);
}

function renderArchitecture(result, cached) {
  architectureResult = result;
  architectureCards.clear();
  const columns = byId("architecture-columns");
  columns.replaceChildren();
  byId("architecture-overview").textContent = result.overview;
  for (const [layer, label] of architectureLayers) {
    const components = result.nodes.filter((component) => component.layer === layer);
    if (!components.length) continue;
    const lane = element("section", undefined, "architecture-lane");
    lane.dataset.layer = layer;
    lane.append(element("h4", label));
    for (const component of components) {
      const card = element("button", undefined, "architecture-card");
      card.type = "button";
      card.setAttribute("aria-label", component.title);
      card.setAttribute("aria-controls", "component-inspector");
      card.setAttribute("aria-pressed", "false");
      card.addEventListener("click", () => selectComponent(component.id));
      const count = component.files.length;
      card.append(element("span", component.title, "architecture-card-title"),
        element("small", count + (count === 1 ? " source file" : " source files")));
      architectureCards.set(component.id, card);
      lane.append(card);
    }
    columns.append(lane);
  }
  const titles = new Map(result.nodes.map(({ id, title }) => [id, title]));
  byId("architecture-connections").replaceChildren(...result.edges.map((edge) => {
    const row = element("li");
    row.append(
      element("strong", titles.get(edge.source) + " → " + titles.get(edge.target)),
      element("small", edge.label + (edge.observed ? " · code link observed" : " · model interpretation")),
    );
    return row;
  }));
  byId("architecture-flow").hidden = !result.edges.length;
  byId("architecture-warnings").replaceChildren(...result.warnings.map((warning) => element("li", warning)));
  byId("architecture-warnings").hidden = !result.warnings.length;
  byId("architecture-result").hidden = false;
  architectureStatus.dataset.state = "complete";
  architectureStatus.textContent = result.model + " · " + result.files_reviewed +
    " source excerpts" + (cached ? " · cached locally" : "");
  diagramViewport.fit();
  selectComponent(result.nodes[0].id);
}

async function generateArchitecture(refresh = false) {
  const run = ++architectureRun;
  const body = lastRepository
    ? { repository_url: lastRepository, commit: currentReport.commit, refresh }
    : { refresh };
  architectureButton.disabled = true;
  architectureStatus.dataset.state = "loading";
  architectureStatus.textContent = "Generating with your local Ollama model…";
  try {
    const data = await readJson("/api/architecture", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }, 620_000);
    if (run !== architectureRun) return;
    renderArchitecture(data.architecture, data.cached);
    architectureButton.textContent = "Regenerate";
  } catch (error) {
    if (run !== architectureRun) return;
    architectureStatus.dataset.state = "error";
    architectureStatus.textContent = error.name === "TimeoutError" ? "Local generation timed out." : error.message;
    architectureButton.textContent = "Try again";
  } finally {
    if (run === architectureRun) architectureButton.disabled = false;
  }
}

architectureButton.addEventListener("click", () => generateArchitecture(Boolean(architectureResult)));
new ResizeObserver(drawArchitectureEdges).observe(architectureMap);
