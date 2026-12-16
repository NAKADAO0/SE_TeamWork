const paths = {
  panel: "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2M9 4v16",
  plus: "M5 12h14M12 5v14",
  close: "M6 6l12 12M18 6 6 18",
  search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0M16 16l5 5",
  grid: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  external: "M6 18 18 6M7 6h11v11",
  right: "m9 6 6 6-6 6",
  back: "m15 6-6 6 6 6",
  box: "M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5",
  folder: "M3 7V5q0-1 1-1h5l3 3h8q1 0 1 1v10q0 2-2 2H5q-2 0-2-2zM3 10h18",
  clip: "m20 11-9 9a5.7 5.7 0 0 1-8-8l9-9a4 4 0 0 1 6 6l-9 9a2.1 2.1 0 0 1-3-3l8-8",
  users:
    "M15 20v-1a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v1M12 7.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0M16 4a3.5 3.5 0 0 1 0 7M18 14q4 1 4 6",
  up: "M12 20V4M5 11l7-7 7 7",
  check: "m4 12 5 5L20 6",
  download: "M12 3v12M7 10l5 5 5-5M3 16v3q0 2 2 2h14q2 0 2-2v-3",
  file: "M6 2h8l5 5v14H5V2zM14 2v6h5M9 12h6M9 16h4",
  list: "M4 6h1M9 6h11M4 12h1M9 12h11M4 18h1M9 18h11",
  chat: "M6 4h12q3 0 3 3v8q0 3-3 3H9l-6 3V7q0-3 3-3",
  graph: "M9 3h6v5H9zM2 16h6v5H2zM16 16h6v5h-6zM12 8v4M5 16v-4h14v4",
  layers: "m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5",
  code: "m7 6-6 6 6 6M17 6l6 6-6 6M14 4l-4 16",
  calendar: "M5 5h14q2 0 2 2v13H3V7q0-2 2-2M7 3v4M17 3v4M3 10h18M7 14h2M13 14h2",
  pen: "M4 16 17 3l4 4L8 20l-5 1zM14 6l4 4",
  store: "M4 10v10h16V10M3 10l2-6h14l2 6a3 3 0 0 1-6 0 3 3 0 0 1-6 0 3 3 0 0 1-6 0M9 20v-5h6v5",
  qa: "M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 11l3 3 5-5",
  expand: "M3 10V3h7M14 3h7v7M21 14v7h-7M10 21H3v-7",
  pause: "M8 5v14M16 5v14",
  play: "M6 4l13 8-13 8z",
};
export const icon = (name) =>
  '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="' +
  (paths[name] || paths.file) +
  '"/></svg>';
