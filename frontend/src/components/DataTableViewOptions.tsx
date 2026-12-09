import type { VisibilityState } from "@tanstack/react-table";
import { SlidersHorizontal } from "lucide-react";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { Popover } from "@astryxdesign/core/Popover";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import type { ViewDensity, ViewLayout } from "../hooks/useViewOptions";

export interface ViewColumnOption {
  id: string;
  label: string;
}

export interface ViewPresetOption {
  id: string;
  label: string;
}

interface DataTableViewOptionsProps {
  density: ViewDensity;
  onDensityChange: (density: ViewDensity) => void;
  layout?: ViewLayout;
  onLayoutChange?: (layout: ViewLayout) => void;
  layoutLabels?: { table?: string; cards?: string };
  columns?: ViewColumnOption[];
  columnVisibility?: VisibilityState;
  onToggleColumn?: (columnId: string, visible: boolean) => void;
  presets?: ViewPresetOption[];
  activePreset?: string | null;
  onSelectPreset?: (presetId: string | null) => void;
  onReset?: () => void;
}

export function DataTableViewOptions({
  density,
  onDensityChange,
  layout,
  onLayoutChange,
  layoutLabels,
  columns,
  columnVisibility,
  onToggleColumn,
  presets,
  activePreset,
  onSelectPreset,
  onReset,
}: DataTableViewOptionsProps) {
  return (
    <Popover
      label="View Options"
      alignment="end"
      width={300}
      padding={3}
      content={
        <VStack gap={3}>
          <VStack gap={1.5}>
            <Text type="supporting" weight="medium" color="secondary">
              Row Density
            </Text>
            <SegmentedControl
              label="Row density"
              size="sm"
              layout="fill"
              value={density}
              onChange={(val) => onDensityChange(val as ViewDensity)}
            >
              <SegmentedControlItem value="compact" label="Compact" />
              <SegmentedControlItem value="comfortable" label="Comfortable" />
              <SegmentedControlItem value="relaxed" label="Relaxed" />
            </SegmentedControl>
          </VStack>

          {layout && onLayoutChange && (
            <VStack gap={1.5}>
              <Text type="supporting" weight="medium" color="secondary">
                Layout Mode
              </Text>
              <SegmentedControl
                label="Layout mode"
                size="sm"
                layout="fill"
                value={layout}
                onChange={(val) => onLayoutChange(val as ViewLayout)}
              >
                <SegmentedControlItem value="table" label={layoutLabels?.table ?? "Table"} />
                <SegmentedControlItem value="cards" label={layoutLabels?.cards ?? "Cards"} />
              </SegmentedControl>
            </VStack>
          )}

          {presets && presets.length > 0 && onSelectPreset && (
            <>
              <Divider />
              <VStack gap={1.5}>
                <Text type="supporting" weight="medium" color="secondary">
                  Quick Filter Presets
                </Text>
                <HStack gap={1.5} wrap="wrap">
                  {presets.map((p) => {
                    const active = activePreset === p.id;
                    return (
                      <Button
                        key={p.id}
                        size="sm"
                        variant={active ? "primary" : "secondary"}
                        label={p.label}
                        onClick={() => onSelectPreset(active ? null : p.id)}
                      />
                    );
                  })}
                </HStack>
              </VStack>
            </>
          )}

          {columns && columns.length > 0 && columnVisibility && onToggleColumn && (
            <>
              <Divider />
              <VStack gap={1.5}>
                <Text type="supporting" weight="medium" color="secondary">
                  Visible Columns
                </Text>
                <VStack gap={1}>
                  {columns.map((col) => {
                    const isVisible = columnVisibility[col.id] !== false;
                    return (
                      <CheckboxInput
                        key={col.id}
                        size="sm"
                        label={col.label}
                        value={isVisible}
                        onChange={(checked) => onToggleColumn(col.id, checked)}
                      />
                    );
                  })}
                </VStack>
              </VStack>
            </>
          )}

          {onReset && (
            <>
              <Divider />
              <HStack justify="end">
                <Button variant="ghost" size="sm" label="Reset View" onClick={onReset} />
              </HStack>
            </>
          )}
        </VStack>
      }
    >
      <Button
        variant="secondary"
        size="sm"
        icon={<SlidersHorizontal className="w-3.5 h-3.5" />}
        label="View Options"
      />
    </Popover>
  );
}
