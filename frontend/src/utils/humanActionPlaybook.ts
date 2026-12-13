import type {
  BacklinkActionItem,
  BrandKit,
  PortalCredentialItem,
  SharedBrowserContext,
} from "../api/client";
import { formatMilestoneLabel, formatSiteTypeLabel } from "./plainLabels";

export type HumanActionCategory =
  | "captcha"
  | "google_sso"
  | "login_or_otp"
  | "external_verify"
  | "file_upload"
  | "password_needed"
  | "robots_or_manual"
  | "safety_warning"
  | "timeout_or_paused";

export type RecommendedOutcome = "resume_bot" | "submit_manual" | "skip_site";

export interface HumanGuideStep {
  title: string;
  detail: string;
  tip?: string;
}

export interface HumanCopyField {
  id: string;
  label: string;
  value: string;
  isLong?: boolean;
  kind: "auth" | "brand" | "post";
}

export interface HumanActionGuidePlan {
  reasonCode: string;
  category: HumanActionCategory;
  headline: string;
  summary: string;
  safetyAlert?: string;
  progressSummary?: string;
  steps: HumanGuideStep[];
  recommendedOutcome: RecommendedOutcome;
  copyFields: HumanCopyField[];
  openUrl: string;
  siteTypeLabel: string;
  expectedEmail: string | null;
  expectedUsername: string | null;
  hasSavedPassword: boolean;
}

function asRecord(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  return {};
}

function asString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function classifyReason(rawReason: string | null | undefined): HumanActionCategory {
  const code = (rawReason || "").trim().toLowerCase();
  if (!code) return "timeout_or_paused";
  if (code.includes("captcha") || code.includes("turnstile") || code.includes("cloudflare")) {
    return "captcha";
  }
  if (code.includes("google_sso") || code.includes("google_login")) {
    return "google_sso";
  }
  if (code.includes("off_domain_verify")) {
    return "external_verify";
  }
  if (code.includes("artifact_upload") || code.includes("upload")) {
    return "file_upload";
  }
  if (code.includes("password_signup")) {
    return "password_needed";
  }
  if (code.includes("prompt_injection")) {
    return "safety_warning";
  }
  if (
    code.includes("robots") ||
    code.includes("missing_llm") ||
    code.includes("llm_budget")
  ) {
    return "robots_or_manual";
  }
  if (code.includes("oauth") || code.includes("login") || code.includes("otp")) {
    return "login_or_otp";
  }
  return "timeout_or_paused";
}

function describeGoalForSiteType(siteType: string, targetUrl: string, brandName: string): string {
  switch (siteType) {
    case "directory_listing":
      return `Submit ${brandName || "your site"} (${targetUrl}) to this directory form.`;
    case "profile_creation":
    case "profile_backlink":
      return `Finish signing in and add your website link (${targetUrl}) to the profile bio or website field.`;
    case "contact_form":
      return `Send your resource suggestion message asking them to include ${targetUrl}.`;
    case "social_post":
      return `Publish the post and make sure your link (${targetUrl}) is included.`;
    case "guest_post":
      return `Publish or submit the article draft with your link (${targetUrl}).`;
    case "comment_tip":
      return `Post the helpful comment mentioning ${targetUrl}.`;
    case "package_registry":
      return `Log in and publish or link your package listing to ${targetUrl}.`;
    default:
      return `Complete the check on this page so your link to ${targetUrl} can be saved.`;
  }
}

export function buildHumanActionGuide({
  action,
  needsHumanReason,
  targetDomain,
  targetUrl,
  brandKit,
  session,
  credentials = [],
}: {
  action?: BacklinkActionItem | null;
  needsHumanReason?: string | null;
  targetDomain?: string | null;
  targetUrl?: string | null;
  brandKit?: Partial<BrandKit> | null;
  session?: SharedBrowserContext["session"] | null;
  credentials?: PortalCredentialItem[];
}): HumanActionGuidePlan {
  const payload = asRecord(action?.payload);
  const targetAsset = asRecord(payload.target_asset);
  const authPlan = asRecord(payload.auth_plan);
  const accountIdentity = asRecord(authPlan.account_identity);
  const content = asRecord(payload.content);
  const postContent = asRecord(content.post_content);

  const reasonCode = (needsHumanReason || action?.needs_human_reason || "manual_verification").trim();
  const category = classifyReason(reasonCode);
  const siteType = asString(payload.site_type) || "directory_listing";
  const siteTypeLabel = formatSiteTypeLabel(siteType);
  const domainLabel = targetDomain || action?.target_domain || "this website";
  const openUrl =
    action?.last_paused_url ||
    targetUrl ||
    action?.target_url ||
    `https://${domainLabel}`;

  const linkToPromote = asString(targetAsset.target_url) || brandKit?.site_url || "";
  const brandName = asString(targetAsset.brand_name) || brandKit?.site_name || "";
  const anchorText = asString(targetAsset.anchor_text) || brandName;

  const matchedCred = credentials[0];
  const googleEmail = asString(authPlan.google_sso_email);
  const expectedEmail =
    matchedCred?.login_email ||
    googleEmail ||
    asString(accountIdentity.email) ||
    brandKit?.support_email ||
    null;
  const expectedUsername =
    matchedCred?.username ||
    session?.portal_username ||
    asString(payload.username_used) ||
    asString(accountIdentity.preferred_username) ||
    brandKit?.handle ||
    null;
  const hasSavedPassword = Boolean(
    matchedCred?.has_password || session?.has_portal_creds || action?.domain_session?.has_portal_creds
  );

  // Build readable progress from milestones
  const milestones = Array.isArray(payload.milestones)
    ? payload.milestones
        .map((m) => asString(asRecord(m).stage))
        .filter(Boolean)
    : [];
  const lastStage = asString(payload.last_stage);
  const uniqueStages = Array.from(new Set([...milestones, ...(lastStage ? [lastStage] : [])]));
  const progressSummary =
    uniqueStages.length > 0
      ? `Completed so far: ${uniqueStages.map((s) => formatMilestoneLabel(s)).join(", ")}.`
      : undefined;

  const taskGoal = describeGoalForSiteType(siteType, linkToPromote || "your website", brandName || "your brand");

  let headline = `Check ${domainLabel} to continue`;
  let summary = `${taskGoal} The assistant paused and needs you to complete this step.`;
  let safetyAlert: string | undefined;
  let recommendedOutcome: RecommendedOutcome = "resume_bot";
  let steps: HumanGuideStep[] = [];

  switch (category) {
    case "captcha": {
      headline = `Solve the human check (CAPTCHA) on ${domainLabel}`;
      summary = `${domainLabel} asked to confirm you are human. Automated helpers are not allowed to solve CAPTCHAs, so it paused for you.`;
      steps = [
        {
          title: "Click inside the browser page and complete the CAPTCHA",
          detail:
            "Look at the page shown here (or open the link). Tick the 'I am not a robot' box, solve the puzzle, or wait for Cloudflare to finish checking.",
          tip: "Do not close the tab once the check passes.",
        },
        {
          title: "Let the assistant finish or submit if the button is right in front of you",
          detail: `${taskGoal} If a login or form appears right after the check, you can either stop here and let the assistant finish, or fill it with the copy buttons below.`,
        },
        {
          title: "Click 'I finished — let assistant continue'",
          detail:
            "This saves your verified browser session so the assistant can finish the submission automatically.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }

    case "google_sso": {
      headline = `Sign in with Google on ${domainLabel}`;
      summary = `${domainLabel} asks for Google Sign-In. For account safety, only you can approve a Google login.`;
      steps = [
        {
          title: "Click 'Continue with Google' on the webpage",
          detail: expectedEmail
            ? `Choose your Google account (${expectedEmail}) when prompted.`
            : "Choose the Google Workspace account you want tied to this site.",
        },
        {
          title: "Complete any 2-step prompt and wait until you are back on the website",
          detail:
            "Make sure the page finishes loading and shows you as signed in (you should see your account menu or dashboard).",
        },
        {
          title: "Click 'I finished — let assistant continue'",
          detail:
            "OAS will securely save this signed-in session so future runs on this website work automatically without asking again.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }

    case "login_or_otp": {
      headline = `Finish logging in on ${domainLabel}`;
      summary = `${domainLabel} needs you to sign in or enter a verification code before the form can be submitted.`;
      steps = [
        {
          title: "Sign in or choose a login option on the webpage",
          detail: expectedEmail
            ? `Use ${expectedEmail}${hasSavedPassword ? " (use the Password copy button below)" : ""}, or click the social login button the site requires.`
            : "Enter your account email/login or use the site's login button.",
        },
        {
          title: "If the site asks for a verification code, check your inbox",
          detail:
            "Open your email (or check the Inbox tab in OAS) for the confirmation code or link, then complete sign-in on this page.",
        },
        {
          title: "Tell OAS when you are logged in",
          detail:
            "Click 'I finished — let assistant continue' to save your login session and let the assistant finish submitting your link.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }

    case "external_verify": {
      headline = `Verify your email link manually on ${domainLabel}`;
      summary = `A confirmation link was sent by email, but it points to a separate web address that OAS blocked from opening automatically as a safety precaution.`;
      safetyAlert =
        "Safety check: Make sure the verification email came from this website before clicking the link in your inbox.";
      steps = [
        {
          title: "Open your email inbox in a normal browser tab",
          detail: expectedEmail
            ? `Check the inbox for ${expectedEmail} (including Spam/Promotions).`
            : "Check the email address used for this website.",
        },
        {
          title: "Click the confirmation link if it looks genuine",
          detail: `Confirm that the page finishes verifying your account on ${domainLabel}.`,
        },
        {
          title: "Return here and choose what happened",
          detail:
            "Click 'I finished — let assistant continue' so the assistant can finish the submission, or 'I submitted it myself' if everything is already published.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }

    case "file_upload": {
      headline = `Upload your logo or file on ${domainLabel}`;
      summary = `${domainLabel} asks to upload an image, logo, or package file that cannot be uploaded automatically.`;
      steps = [
        {
          title: "Use the file upload button on the webpage",
          detail:
            "Click the upload area on the page to attach your brand logo, screenshot, or required file.",
          tip: "You can download your brand logo or screenshots from Settings -> Brand Kit if you don't have them handy.",
        },
        {
          title: "Fill any remaining form fields using the quick-paste buttons below",
          detail: taskGoal,
        },
        {
          title: "Submit the form and record your result",
          detail:
            "If you submit it yourself, click 'I submitted it myself — save my link' and paste the published page link.",
        },
      ];
      recommendedOutcome = "submit_manual";
      break;
    }

    case "password_needed": {
      headline = `Create or enter a password on ${domainLabel}`;
      summary = `${domainLabel} requires a password to create an account or sign in, and none was saved for it yet.`;
      steps = [
        {
          title: "Fill in the email and choose a strong password on the page",
          detail: expectedEmail
            ? `Use ${expectedEmail} for the email field, and pick a unique password you'd like to keep.`
            : "Enter your support email and set a unique password.",
        },
        {
          title: "Save the login into OAS so you never have to re-type it",
          detail:
            "After signing in, use 'Save Login to Vault' (or tell OAS below that you finished) so OAS remembers the session.",
        },
        {
          title: "Click 'I finished — let assistant continue'",
          detail: "The assistant will pick up from your signed-in tab and complete the listing.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }

    case "safety_warning": {
      headline = `Safety check triggered on ${domainLabel}`;
      summary = `The automated helper noticed unusual or untrusted text on ${domainLabel} that looked like a prompt-injection attempt and stopped immediately.`;
      safetyAlert =
        "Security warning: Review the webpage carefully. If the site looks spammy, suspicious, or low-quality, choose 'Skip or block this site' below.";
      steps = [
        {
          title: "Inspect the webpage visually",
          detail: `Check whether ${domainLabel} is a legitimate directory or community site.`,
        },
        {
          title: "Either skip the site or finish safely yourself",
          detail:
            "If it looks untrustworthy, click 'Skip or block this site'. If it is a real site that just had weird page text, you can submit it manually and save the link.",
        },
      ];
      recommendedOutcome = "skip_site";
      break;
    }

    case "robots_or_manual": {
      const isRobots = reasonCode.toLowerCase().includes("robots");
      headline = isRobots
        ? `${domainLabel} blocks automated bots — submit manually`
        : `Complete this submission on ${domainLabel}`;
      summary = isRobots
        ? `${domainLabel}'s robots.txt policy blocks automated tools, so only a human should submit it directly.`
        : `Automated browser assistance is currently paused or over its daily limit, so you can complete ${domainLabel} directly.`;
      steps = [
        {
          title: "Open the target page",
          detail: `Open ${openUrl} in the Live Browser or in your own browser.`,
        },
        {
          title: "Fill out the form with the ready-to-copy details below",
          detail: taskGoal,
        },
        {
          title: "Save your live link",
          detail:
            "Once submitted, copy the page URL where your link or profile appears and click 'I submitted it myself — save my link'.",
        },
      ];
      recommendedOutcome = "submit_manual";
      break;
    }

    default: {
      headline = `Continue or finish ${domainLabel}`;
      summary = `${taskGoal} The assistant paused (${reasonCode.replace(/_/g, " ")}) and is waiting on this page.`;
      steps = [
        {
          title: "Look at where the page is right now",
          detail:
            "Check whether the website is asking you to log in, confirm a checkbox, or fill in a required field.",
        },
        {
          title: "Complete the stuck step using the quick-copy details below",
          detail:
            "If a field is blank, click its Copy or 'Type into Browser' button below instead of retyping it manually.",
        },
        {
          title: "Choose how to finish",
          detail:
            "If you only signed in or solved a check, click 'I finished — let assistant continue'. If you already submitted the whole form, click 'I submitted it myself — save my link'.",
        },
      ];
      recommendedOutcome = "resume_bot";
      break;
    }
  }

  // Assemble clean copy fields for non-developers
  const copyFields: HumanCopyField[] = [];
  if (expectedEmail) {
    copyFields.push({ id: "login_email", label: "Account Email", value: expectedEmail, kind: "auth" });
  }
  if (expectedUsername) {
    copyFields.push({ id: "username", label: "Username / Handle", value: expectedUsername, kind: "auth" });
  }
  if (linkToPromote) {
    copyFields.push({ id: "target_url", label: "Website URL to Link", value: linkToPromote, kind: "brand" });
  }
  if (anchorText) {
    copyFields.push({ id: "brand_name", label: "Brand / Link Name", value: anchorText, kind: "brand" });
  }
  const tagline = asString(content.tagline) || brandKit?.tagline || "";
  if (tagline) {
    copyFields.push({ id: "tagline", label: "One-Line Tagline", value: tagline, kind: "brand" });
  }
  const shortBio = asString(content.short_bio) || brandKit?.short_description || "";
  if (shortBio) {
    copyFields.push({ id: "short_bio", label: "Short Description", value: shortBio, isLong: true, kind: "brand" });
  }
  const longDesc = asString(content.long_description) || brandKit?.long_description || "";
  if (longDesc) {
    copyFields.push({ id: "long_desc", label: "Full Description", value: longDesc, isLong: true, kind: "brand" });
  }
  const pitch = asString(content.short_pitch);
  if (pitch) {
    copyFields.push({ id: "pitch", label: "Suggested Message", value: pitch, isLong: true, kind: "post" });
  }
  const postTitle = asString(postContent.title);
  if (postTitle) {
    copyFields.push({ id: "post_title", label: "Post Title", value: postTitle, kind: "post" });
  }
  const postBody = asString(postContent.body_markdown);
  if (postBody) {
    copyFields.push({ id: "post_body", label: "Post Content", value: postBody, isLong: true, kind: "post" });
  }
  const categories = asStringList(content.categories);
  if (categories.length > 0) {
    copyFields.push({ id: "categories", label: "Categories", value: categories.join(", "), kind: "brand" });
  }

  return {
    reasonCode,
    category,
    headline,
    summary,
    safetyAlert,
    progressSummary,
    steps,
    recommendedOutcome,
    copyFields,
    openUrl,
    siteTypeLabel,
    expectedEmail,
    expectedUsername,
    hasSavedPassword,
  };
}
