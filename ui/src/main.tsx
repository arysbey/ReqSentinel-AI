import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { PrefsProvider, applyPrefs, readPrefs } from "./prefs";
import { WorkspaceProvider } from "./store";
import { ToastProvider } from "./toast";
import "./fonts.css";
import "./styles.css";

applyPrefs(readPrefs()); // theme and motion before the first paint

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <PrefsProvider>
      <ToastProvider>
        <WorkspaceProvider>
          <App />
        </WorkspaceProvider>
      </ToastProvider>
    </PrefsProvider>
  </StrictMode>,
);
