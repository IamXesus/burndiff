import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { LocalSetup } from "./LocalSetup";
import { StoragePage } from "./Storage";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    {location.search === "?local=setup" ? <LocalSetup /> : location.search === "?local=storage" ? <StoragePage /> : <App />}
  </StrictMode>,
);
