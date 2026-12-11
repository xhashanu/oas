import React from "react";
import { Drawer, DrawerHeader } from "@astryxdesign/core/Drawer";
import { Layout, LayoutContent } from "@astryxdesign/core/Layout";
import { VStack } from "@astryxdesign/core/Stack";

export function Sheet({
  open,
  onOpenChange,
  title,
  subtitle,
  children,
  widthClass = "sm:max-w-2xl",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  widthClass?: string;
}) {
  const width = widthClass.includes("6xl")
    ? 1120
    : widthClass.includes("5xl")
      ? 980
      : widthClass.includes("4xl")
        ? 860
        : widthClass.includes("3xl")
          ? 760
          : widthClass.includes("2xl")
            ? 680
            : widthClass.includes("xl")
              ? 580
              : 520;

  return (
    <Drawer
      isOpen={open}
      onOpenChange={onOpenChange}
      side="end"
      width={width}
      purpose="info"
      label={title}
      padding={0}
    >
      <Layout
        height="fill"
        header={
          <DrawerHeader
            title={title}
            subtitle={subtitle}
            onOpenChange={onOpenChange}
            hasDivider
          />
        }
        content={
          <LayoutContent padding={5}>
            <VStack gap={4}>{children}</VStack>
          </LayoutContent>
        }
      />
    </Drawer>
  );
}
