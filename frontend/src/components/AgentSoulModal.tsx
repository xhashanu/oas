import { useEffect, useState } from "react";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { FormLayout } from "@astryxdesign/core/FormLayout";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { AgentProfileItem, api } from "../api/client";
import { Switch } from "./ui";

export function AgentSoulModal({
  agent,
  isOpen,
  onOpenChange,
  onSaved,
  onNotify,
}: {
  agent: AgentProfileItem | null;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved: () => void;
  onNotify: (msg: string, kind?: "info" | "error") => void;
}) {
  const [soulMd, setSoulMd] = useState("");
  const [instructionsMd, setInstructionsMd] = useState("");
  const [modelOverride, setModelOverride] = useState("");
  const [dailyCap, setDailyCap] = useState("100000");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!agent) return;
    setSoulMd(agent.soul_md);
    setInstructionsMd(agent.instructions_md);
    setModelOverride(agent.model_override ?? "");
    setDailyCap(String(agent.daily_token_cap ?? 100000));
    setEnabled(agent.enabled);
  }, [agent]);

  if (!agent) return null;

  async function handleSave() {
    if (!agent) return;
    setSaving(true);
    try {
      const capNum = Number(dailyCap);
      await api.updateAgentProfile(agent.slug, {
        soul_md: soulMd,
        instructions_md: instructionsMd,
        enabled,
        model_override: modelOverride.trim() || undefined,
        clear_model_override: !modelOverride.trim(),
        daily_token_cap: Number.isFinite(capNum) && capNum >= 1000 ? capNum : undefined,
      });
      onNotify(`Saved Soul & Instructions for ${agent.name}`);
      onSaved();
      onOpenChange(false);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to update agent", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog isOpen={isOpen} onOpenChange={onOpenChange} width={680} purpose="form" padding={0}>
      <Layout
        height="auto"
        header={
          <DialogHeader
            title={`${agent.name} — Soul & Instructions`}
            subtitle={agent.role_title}
            onOpenChange={onOpenChange}
            hasDivider
          />
        }
        content={
          <LayoutContent padding={4}>
            <VStack gap={4}>
              <HStack justify="between" align="center" width="100%">
                <Text size="sm" color="secondary">
                  Employee active in autonomous rotation ({enabled ? "Enabled" : "Paused"})
                </Text>
                <Switch checked={enabled} onCheckedChange={setEnabled} />
              </HStack>
              <Divider />
              <FormLayout>
                <TextArea
                  label="Soul (Identity, Values & Authority Mindset)"
                  value={soulMd}
                  onChange={setSoulMd}
                  rows={4}
                />
                <TextArea
                  label="Instructions (Operating Playbook & Guardrails)"
                  value={instructionsMd}
                  onChange={setInstructionsMd}
                  rows={5}
                />
                <HStack gap={3} align="center" wrap="wrap">
                  <TextInput
                    label="Model Override (optional)"
                    placeholder="e.g. gemini-2.5-flash"
                    value={modelOverride}
                    onChange={setModelOverride}
                  />
                  <TextInput
                    label="Daily Token Cap"
                    value={dailyCap}
                    onChange={setDailyCap}
                  />
                </HStack>
              </FormLayout>
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter hasDivider>
            <HStack justify="end" gap={2} width="100%">
              <Button label="Cancel" variant="ghost" size="sm" onClick={() => onOpenChange(false)} />
              <Button
                label={saving ? "Saving..." : "Save Soul"}
                variant="primary"
                size="sm"
                isDisabled={saving}
                onClick={() => void handleSave()}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
