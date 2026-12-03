import React from "react";
import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/style.css";
import "./styles.css";
import { OrchestrationApp } from "./OrchestrationApp.jsx";

export function mountOrchestrationFlow(container, initialProps = {}) {
  const root = createRoot(container);
  let currentProps = { ...initialProps };
  root.render(<OrchestrationApp {...currentProps} />);

  return {
    update(nextProps = {}) {
      currentProps = { ...currentProps, ...nextProps };
      root.render(<OrchestrationApp {...currentProps} />);
    },
    unmount() {
      root.unmount();
    },
  };
}
