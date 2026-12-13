import React from "react";
import { Badge, type BadgeVariant } from "@astryxdesign/core/Badge";
import {
  Button as AstryxButton,
  type ButtonSize,
  type ButtonVariant,
} from "@astryxdesign/core/Button";
import { Card as AstryxCard } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { Heading } from "@astryxdesign/core/Heading";
import { Layout, LayoutContent } from "@astryxdesign/core/Layout";
import { Spinner } from "@astryxdesign/core/Spinner";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { StatusDot, type StatusDotVariant } from "@astryxdesign/core/StatusDot";
import { Switch as AstryxSwitch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { formatStatusLabel } from "../utils/plainLabels";

const BADGE_VARIANT_MAP: Record<string, BadgeVariant> = {
  // Verification statuses
  verified: "success",
  risky: "warning",
  guess: "info",
  unverified: "neutral",
  invalid: "error",

  // Severities
  critical: "error",
  high: "warning",
  medium: "warning",
  low: "info",
  info: "info",

  // Outreach & Growth lifecycle
  qualified: "success",
  approved: "success",
  sent: "info",
  completed: "success",
  achieved: "success",
  replied: "purple",
  positive: "success",
  active: "success",
  merged: "success",
  resolved: "success",
  succeeded: "success",
  clean: "success",
  ok: "success",
  needs_review: "warning",
  pending: "warning",
  pending_review: "warning",
  queued: "info",
  queued_send: "info",
  running: "info",
  open: "warning",
  pr_opened: "info",
  rejected: "error",
  bounced: "error",
  suppressed: "error",
  failed: "error",
  resolved_failed: "neutral",
  dead_letter: "error",
  paused: "neutral",
  cancelled: "neutral",
  new: "info",

  // Multi-funnel backlink statuses & rel attributes
  discovered: "neutral",
  pending_approval: "warning",
  needs_human_action: "warning",
  submitted: "info",
  verified_live: "success",
  dofollow: "success",
  canonical: "purple",
  nofollow: "info",
  missing: "error",
  unreachable: "error",
  github_awesome: "purple",

  // Site authentication & automation classification states
  logged_in: "success",
  public_supported: "info",
  login_required: "warning",
  unclassified: "neutral",
  blocked: "error",
  ip_blocked: "error",
  discarded: "error",
  broken_site: "error",
};

/**
 * Accessible status indicator pairing Astryx StatusDot (aria-label only) with visible Text.
 */
export function StatusIndicator({
  variant,
  text,
  isPulsing = false,
}: {
  variant: StatusDotVariant;
  text: string;
  isPulsing?: boolean;
}) {
  return (
    <HStack gap={1.5} align="center">
      <StatusDot variant={variant} label={text} isPulsing={isPulsing} />
      <Text type="supporting" color="secondary">
        {text}
      </Text>
    </HStack>
  );
}

export function StatusBadge({
  status,
  value,
  raw = false,
  className,
}: {
  status?: string;
  value?: string;
  raw?: boolean;
  className?: string;
}) {
  const display = status ?? value ?? "unknown";
  const key = display.toLowerCase();
  const variant = BADGE_VARIANT_MAP[key] ?? "neutral";
  const label = raw ? display : formatStatusLabel(display);
  return <Badge variant={variant} label={label} className={className} />;
}

export interface ButtonProps {
  children?: React.ReactNode;
  label?: string;
  variant?: "default" | "primary" | "secondary" | "outline" | "ghost" | "destructive" | "success";
  size?: "sm" | "default" | "md" | "lg" | "icon";
  type?: "button" | "submit" | "reset";
  disabled?: boolean;
  isDisabled?: boolean;
  isLoading?: boolean;
  icon?: React.ReactNode;
  endContent?: React.ReactNode;
  className?: string;
  title?: string;
  "aria-label"?: string;
  onClick?: React.MouseEventHandler<HTMLButtonElement>;
}

const BUTTON_VARIANT_MAP: Record<NonNullable<ButtonProps["variant"]>, ButtonVariant> = {
  default: "primary",
  primary: "primary",
  secondary: "secondary",
  outline: "secondary",
  ghost: "ghost",
  destructive: "destructive",
  success: "primary",
};

const BUTTON_SIZE_MAP: Record<NonNullable<ButtonProps["size"]>, ButtonSize> = {
  sm: "sm",
  default: "md",
  md: "md",
  lg: "lg",
  icon: "md",
};

export function Button({
  children,
  label,
  variant = "primary",
  size = "md",
  type = "button",
  disabled,
  isDisabled,
  isLoading,
  icon,
  endContent,
  className,
  title,
  "aria-label": ariaLabel,
  onClick,
}: ButtonProps) {
  const mappedVariant = BUTTON_VARIANT_MAP[variant] ?? "primary";
  const mappedSize = BUTTON_SIZE_MAP[size] ?? "md";
  const isIconOnly = size === "icon";
  const resolvedLabel =
    ariaLabel || label || (typeof children === "string" ? children : title) || "Action";

  return (
    <AstryxButton
      type={type}
      variant={mappedVariant}
      size={mappedSize}
      label={resolvedLabel}
      isDisabled={Boolean(disabled || isDisabled)}
      isLoading={isLoading}
      isIconOnly={isIconOnly}
      icon={isIconOnly ? icon ?? children : icon}
      endContent={endContent}
      tooltip={title}
      className={className}
      onClick={onClick}
    >
      {!isIconOnly && children ? children : undefined}
    </AstryxButton>
  );
}

export function Card({
  title,
  subtitle,
  actions,
  children,
  className = "",
}: {
  title?: string;
  subtitle?: string;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <AstryxCard padding={4} elevation="low" className={className}>
      <VStack gap={3}>
        {(title || subtitle || actions) && (
          <>
            <HStack justify="between" align="center" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                {title && <Heading level={3}>{title}</Heading>}
                {subtitle && (
                  <Text type="supporting" color="secondary">
                    {subtitle}
                  </Text>
                )}
              </VStack>
              {actions && (
                <HStack gap={2} align="center" wrap="wrap">
                  {actions}
                </HStack>
              )}
            </HStack>
            <Divider />
          </>
        )}
        {children}
      </VStack>
    </AstryxCard>
  );
}

export function Switch({
  checked,
  onCheckedChange,
  disabled,
  ariaLabel,
}: {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  return (
    <AstryxSwitch
      label={ariaLabel || "Toggle setting"}
      isLabelHidden
      value={checked}
      onChange={(next) => onCheckedChange(next)}
      isDisabled={disabled}
      size="sm"
    />
  );
}

export function Modal({
  open,
  onOpenChange,
  title,
  description,
  children,
  maxWidthClass = "max-w-2xl",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: React.ReactNode;
  maxWidthClass?: string;
}) {
  const width = maxWidthClass.includes("4xl")
    ? 880
    : maxWidthClass.includes("3xl")
      ? 760
      : maxWidthClass.includes("xl")
        ? 640
        : maxWidthClass.includes("lg")
          ? 520
          : 640;

  return (
    <Dialog isOpen={open} onOpenChange={onOpenChange} width={width} maxHeight="88dvh" padding={0}>
      <Layout
        height="auto"
        header={
          <DialogHeader
            title={title}
            subtitle={description}
            onOpenChange={onOpenChange}
            hasDivider
          />
        }
        content={<LayoutContent padding={4}>{children}</LayoutContent>}
      />
    </Dialog>
  );
}

export function LoadingState({ text = "Loading..." }: { text?: string }) {
  return (
    <VStack gap={3} align="center" justify="center" padding={8}>
      <Spinner size="md" />
      <Text type="supporting" color="secondary">
        {text}
      </Text>
    </VStack>
  );
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

export function normalizeExternalHttpUrl(raw: string | null | undefined): string | null {
  if (!raw || !raw.trim()) return null;
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}

export function formatAuthStateLabel(authState: string | null | undefined): string {
  switch ((authState || "unclassified").toLowerCase()) {
    case "logged_in":
      return "Signed in (auto)";
    case "public_supported":
      return "Open form (auto)";
    case "login_required":
      return "Needs login";
    case "blocked":
      return "Blocked";
    default:
      return "Not checked yet";
  }
}
