import { useCallback, useEffect, useState } from "react";
import type { VisibilityState } from "@tanstack/react-table";
import type { TableDensity } from "@astryxdesign/core/Table";

export type ViewDensity = "compact" | "comfortable" | "relaxed";
export type ViewLayout = "table" | "cards";

export interface ViewOptionsState {
  density: ViewDensity;
  layout: ViewLayout;
  columnVisibility: VisibilityState;
  activePreset: string | null;
}

export function toAstryxTableDensity(density: ViewDensity): TableDensity {
  if (density === "comfortable") return "balanced";
  if (density === "relaxed") return "spacious";
  return "compact";
}

export function useViewOptions(
  storageKey: string,
  defaults: Partial<ViewOptionsState> = {}
) {
  const initial: ViewOptionsState = {
    density: defaults.density ?? "compact",
    layout: defaults.layout ?? "table",
    columnVisibility: defaults.columnVisibility ?? {},
    activePreset: defaults.activePreset ?? null,
  };

  const [options, setOptions] = useState<ViewOptionsState>(() => {
    try {
      const raw = window.localStorage.getItem(storageKey);
      if (!raw) return initial;
      const parsed = JSON.parse(raw) as Partial<ViewOptionsState>;
      return {
        density:
          parsed.density === "compact" ||
          parsed.density === "comfortable" ||
          parsed.density === "relaxed"
            ? parsed.density
            : initial.density,
        layout:
          parsed.layout === "table" || parsed.layout === "cards"
            ? parsed.layout
            : initial.layout,
        columnVisibility:
          parsed.columnVisibility && typeof parsed.columnVisibility === "object"
            ? parsed.columnVisibility
            : initial.columnVisibility,
        activePreset:
          typeof parsed.activePreset === "string" || parsed.activePreset === null
            ? parsed.activePreset
            : initial.activePreset,
      };
    } catch {
      return initial;
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(options));
    } catch {
      // Ignore storage quota errors in restricted browser contexts
    }
  }, [storageKey, options]);

  const setDensity = useCallback((density: ViewDensity) => {
    setOptions((prev) => ({ ...prev, density }));
  }, []);

  const setLayout = useCallback((layout: ViewLayout) => {
    setOptions((prev) => ({ ...prev, layout }));
  }, []);

  const setColumnVisibility = useCallback(
    (
      updater:
        | VisibilityState
        | ((old: VisibilityState) => VisibilityState)
    ) => {
      setOptions((prev) => ({
        ...prev,
        columnVisibility:
          typeof updater === "function" ? updater(prev.columnVisibility) : updater,
      }));
    },
    []
  );

  const toggleColumn = useCallback((columnId: string, visible: boolean) => {
    setOptions((prev) => ({
      ...prev,
      columnVisibility: { ...prev.columnVisibility, [columnId]: visible },
    }));
  }, []);

  const setActivePreset = useCallback((activePreset: string | null) => {
    setOptions((prev) => ({ ...prev, activePreset }));
  }, []);

  const resetOptions = useCallback(() => {
    setOptions(initial);
  }, [initial.density, initial.layout, initial.activePreset]);

  return {
    options,
    tableDensity: toAstryxTableDensity(options.density),
    setDensity,
    setLayout,
    setColumnVisibility,
    toggleColumn,
    setActivePreset,
    resetOptions,
  };
}
