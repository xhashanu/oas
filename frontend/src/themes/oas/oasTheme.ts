import { defineTheme } from "@astryxdesign/core/theme";
import { neutralTheme } from "@astryxdesign/theme-neutral/built";
import { palette } from "./oas.palette";

const { cobalt } = palette;

export const colorModes = ["light", "dark"] as const;

export const oasTheme = defineTheme({
  name: "oas",
  extends: neutralTheme,

  typography: {
    scale: { base: 14, ratio: 1.2 },
    body: {
      family: "Figtree",
      fallbacks:
        '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif',
    },
    heading: {
      family: "Figtree",
      fallbacks:
        '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif',
      weights: { 1: "semibold", 2: "semibold", 3: "semibold", 4: "medium" },
    },
    code: {
      family: "ui-monospace",
      fallbacks:
        '"SF Mono", Monaco, Consolas, "Liberation Mono", "Courier New", monospace',
    },
  },

  tokens: {
    "--color-accent": [cobalt.light[40], cobalt.dark[65]],
    "--color-on-accent": [cobalt.light[95], cobalt.dark[5]],
    "--color-accent-muted": [cobalt.light[90], `${cobalt.dark[30]}66`],
    "--color-text-accent": [cobalt.light[35], cobalt.dark[70]],
    "--color-icon-accent": [cobalt.light[35], cobalt.dark[70]],
  },
});

export default oasTheme;
