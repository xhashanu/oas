import React, { useState } from "react";
import { ShieldCheck } from "lucide-react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { Heading } from "@astryxdesign/core/Heading";
import { Icon } from "@astryxdesign/core/Icon";
import { Layout, LayoutContent } from "@astryxdesign/core/Layout";
import { Section } from "@astryxdesign/core/Section";
import { HStack, VStack } from "@astryxdesign/core/Stack";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { api, ApiError } from "../api/client";

export function LoginView({ onSuccess }: { onSuccess: () => void }) {
  const [apiKey, setApiKey] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      await api.login(apiKey.trim());
      onSuccess();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Failed to sign in");
    } finally {
      setLoading(false);
    }
  };

  return (
    <Layout height="fill" padding={6}>
      <LayoutContent>
        <VStack align="center" justify="center" minHeight="85dvh">
          <Card width="100%" maxWidth={440} padding={6} elevation="high">
            <VStack gap={5}>
              <HStack gap={3} align="center">
                <Section variant="muted" padding={2}>
                  <Icon icon={ShieldCheck} size="md" color="accent" />
                </Section>
                <VStack gap={0.5}>
                  <Heading level={1}>Sign in to OAS</Heading>
                  <Text type="supporting" color="secondary">
                    Website growth, outreach, and guided tasks
                  </Text>
                </VStack>
              </HStack>

              <Divider />

              <form onSubmit={(e) => void handleSubmit(e)}>
                <VStack gap={4}>
                  <TextInput
                    type="password"
                    label="Access Key"
                    isRequired
                    value={apiKey}
                    onChange={(val) => setApiKey(val)}
                    placeholder="Paste your access key..."
                    autoComplete="off"
                    hasAutoFocus
                  />

                  {error && (
                    <Banner
                      status="error"
                      container="card"
                      title="Sign-in failed"
                      description={error}
                    />
                  )}

                  <Button
                    type="submit"
                    variant="primary"
                    width="100%"
                    isLoading={loading}
                    isDisabled={loading || !apiKey.trim()}
                    label={loading ? "Signing in..." : "Sign in"}
                  />

                  <Text type="supporting" color="secondary">
                    Your access key starts a temporary session for this browser and is never saved permanently on your device.
                  </Text>
                </VStack>
              </form>
            </VStack>
          </Card>
        </VStack>
      </LayoutContent>
    </Layout>
  );
}
