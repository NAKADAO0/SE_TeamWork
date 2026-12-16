import { ExecutableFlow } from "./ExecutableFlow.jsx";
import React from "react";
import { createRoot } from "react-dom/client";
import "@xyflow/react/dist/style.css";
import "./styles.css";
import { OrchestrationApp } from "./OrchestrationApp.jsx";

export function mountOrchestrationFlow(container, initialProps = {}) {
  const root = createRoot(container);
  let currentProps = { ...initialProps };
  const render = () =>
    root.render(
      currentProps.compiled ? <ExecutableFlow {...currentProps} /> : <OrchestrationApp {...currentProps} />,
    );
  render();

  return {
    update(nextProps = {}) {
      currentProps = { ...currentProps, ...nextProps };
      render();
    },
    unmount() {
      root.unmount();
    },
  };
}
