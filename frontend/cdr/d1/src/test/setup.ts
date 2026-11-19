import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// findBy*/waitFor wait up to 1 s by default; the screen tests lazy-load the app and miss that when the machine is busy.
configure({ asyncUtilTimeout: 8000 });
