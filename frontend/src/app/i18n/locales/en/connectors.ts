/**
 * Connectors strings (English source of truth): the Connectors page, the
 * Google card, root's Google setup wizard, the Google sign-in button, and the
 * notices Google's OAuth callback leaves in the URL. Account emails, client
 * IDs, scopes, and URLs are shown verbatim and never translated.
 */
export const connectors = {
  page: {
    eyebrow: "Connections",
    title: "Connectors",
    description:
      "Link your own outside accounts so your assistant can work with them. Only you can see what is linked here.",
    loading: "Loading connectors",
    listLabel: "Available connectors",
  },
  google: {
    name: "Google (Gmail, Google Calendar, and Google Contacts)",
    summary:
      "Let your assistant search and read your mail, write drafts, and look after your calendar and contacts.",
    logoLabel: "Google",
    notConfiguredUser:
      "Google is not set up on this archive yet. Ask the administrator to set it up.",
    notConfiguredRoot:
      "Google is not set up on this archive yet. Setup takes about ten minutes in Google Cloud Console.",
    turnedOffRoot:
      "The Google OAuth client is saved but switched off, so no one can connect Google or sign in with it.",
    turnedOffLinked:
      "The administrator has switched Google off, so your assistant cannot use it for now.",
    setUp: "Set up Google",
    permissionsTitle: "What your assistant may do",
    permissionRead: "Search and read your mail and contacts, sort mail with labels, and write drafts.",
    permissionAsk:
      "Sending mail, moving mail to Trash, adding, changing, or deleting calendar events, and adding, changing, or deleting contacts always ask you first.",
    permissionSignIn: "Once linked, you can also sign in to this archive with Google.",
    connect: "Connect Google account",
    opening: "Opening Google…",
    accountLabel: "Account",
    statusActive: "Connected",
    statusError: "Needs reconnecting",
    connectedOn: "Connected on {date}",
    servicesLabel: "Access granted",
    gmail: "Gmail",
    calendar: "Google Calendar",
    contacts: "Google Contacts",
    contactsMissing:
      "This connection was made before Google Contacts was available. Reconnect Google and allow Contacts so your assistant can work with your contacts; Gmail and Google Calendar keep working meanwhile.",
    granted: "{service}: granted",
    notGranted: "{service}: not granted",
    reasonLabel: "Why",
    reconnect: "Reconnect",
    disconnect: "Disconnect",
    reason: {
      google_token_revoked:
        "Google no longer accepts this connection: access was removed in your Google account, or it expired.",
      google_reconnect_needed: "The stored connection can no longer be used.",
      google_scope_missing:
        "Some access was not granted when you linked. Reconnect and tick every box Google shows.",
      unknown: "Google stopped accepting this connection.",
    },
    disconnectDialog: {
      eyebrow: "Google",
      title: "Disconnect Google?",
      body: "Your assistant will stop using the Gmail, Google Calendar, and Google Contacts of {account}, and you will no longer be able to sign in with Google. Nothing in your mailbox, calendar, or contacts is deleted, and you can connect again at any time.",
      confirm: "Disconnect",
      working: "Disconnecting…",
      cancel: "Cancel",
    },
    disconnected: "Google disconnected.",
  },
  client: {
    title: "Google OAuth client",
    description:
      "Shared by every account for linking Google and for Google sign-in. Only the administrator sees this.",
    clientId: "Client ID",
    redirectUri: "Redirect URI",
    state: "State",
    on: "On",
    off: "Off",
    checked: "Checked by Google {time}",
    neverChecked: "Not checked yet",
    edit: "Edit",
    remove: "Remove",
    removeDialog: {
      eyebrow: "Google OAuth client",
      title: "Remove the Google OAuth client?",
      body: "Google sign-in and the Gmail, Calendar, and Contacts tools stop for every account until Google is set up again. Linked accounts stay linked and work again once a client is saved.",
      confirm: "Remove",
      working: "Removing…",
      cancel: "Cancel",
    },
    removed: "Google OAuth client removed.",
    settingsLink: "Manage on the Connectors page",
    settingsDescription:
      "Google sign-in and the Gmail and Google Calendar connector use one OAuth client from your own Google Cloud project. Set it up or change it on the Connectors page.",
    notConfigured: "Not set up",
  },
  wizard: {
    eyebrowSetup: "Set up Google",
    eyebrowEdit: "Edit Google OAuth client",
    title: "Connect this archive to Google",
    progress: "Step {current} of {total}",
    stepsLabel: "Setup steps",
    openInConsole: "Opens Google Cloud Console in a new tab",
    back: "Back",
    next: "Next",
    cancel: "Cancel",
    steps: {
      project: "Project",
      consent: "Consent screen",
      client: "OAuth client",
      credentials: "Client ID and secret",
    },
    project: {
      heading: "Create a Google Cloud project",
      intro:
        "The project holds this archive's access to Google. Sign in to Google Cloud Console with an account you control; the project is free.",
      create: "Create a project",
      createHint: "Any name works, for example “Apsor Archive”.",
      apis: "Then enable these three APIs in that project:",
      gmailApi: "Enable the Gmail API",
      calendarApi: "Enable the Google Calendar API",
      peopleApi: "Enable the Google People API (for contacts)",
      apisHint: "Before pressing Enable, check that the project picker at the top shows your new project.",
    },
    consent: {
      heading: "Set up the OAuth consent screen",
      intro:
        "This is what people see when they connect Google. Under Branding, give the app a name (for example “Apsor Archive”) and your email address.",
      open: "Open Branding",
      audience: "Under Audience, choose External.",
      openAudience: "Open Audience",
      scopes: "Under Data access, press Add or remove scopes and add these five:",
      openScopes: "Open Data access",
      copyScope: "Copy {scope}",
      publishTitle: "Publish the app",
      publishBody:
        "While the app is in Testing, Google ends every connection after 7 days and everyone has to reconnect. Under Audience, press Publish app. Adding people as test users also works, but they will need to reconnect every week.",
      unverified:
        "Google will warn that the app is not verified, because Google has not reviewed this private archive. That is expected: choose Advanced, then continue.",
    },
    client: {
      heading: "Create the OAuth client",
      intro: "Under Clients, press Create client.",
      open: "Open Clients",
      type: "Set Application type to Web application.",
      redirect: "Under Authorized redirect URIs, add exactly this address:",
      copyRedirect: "Copy the redirect URI",
      after:
        "Press Create. Google shows the client ID and the client secret; keep that window open for the next step.",
      httpsTitle: "Google needs https",
      httpsBody:
        "This page is open at {origin}. Google accepts plain http only for localhost. Open the archive at its https address, then start the setup again.",
    },
    credentials: {
      heading: "Paste the client ID and secret",
      intro: "Saving asks Google to check them first, so a typo is caught now.",
      clientId: "Client ID",
      clientIdHint: "It ends in .apps.googleusercontent.com.",
      clientIdInvalid: "A client ID uses only letters, digits, dots, dashes, and underscores.",
      secret: "Client secret",
      secretHint: "It usually starts with GOCSPX-.",
      secretKeep: "Leave blank to keep the stored secret.",
      redirect: "Redirect URI",
      redirectChanged:
        "The saved redirect URI is {saved}. Saving from this page replaces it with the address above; make sure Google lists it too.",
      enabled: "Allow Google",
      enabledHint: "Accounts can connect Google and sign in with it.",
      save: "Check and save",
      saving: "Checking with Google…",
      saved: "Google is set up. Accounts can now connect Google from Connectors.",
      updated: "Google OAuth client saved.",
    },
  },
  errors: {
    google_client_test_failed:
      "Google did not accept this client ID and secret. Check that both come from the same OAuth client, that its type is Web application, and that the secret was copied in full.",
    google_redirect_uri_invalid:
      "The redirect address was refused. Open the archive at its https address and try again.",
    google_client_secret_required: "Enter the client secret.",
    google_unreachable: "Google could not be reached just now. Try again in a moment.",
    google_not_configured: "Google is not set up on this archive. Ask the administrator.",
    google_link_impersonation_forbidden:
      "You are viewing this account as the administrator. Only its owner can connect their Google account.",
    google_not_connected: "No Google account is connected.",
    invalid_request: "Check the client ID and secret and try again.",
    unknown: "Something went wrong. Try again.",
  },
  redirect: {
    linked: "Google account connected. Your assistant can now use Gmail and Google Calendar.",
    notLinked:
      "This Google account isn't linked to any archive account. Sign in with your password, then connect Google from Connectors.",
    google_state_invalid:
      "The Google step took too long or finished in another browser. Try again.",
    google_access_denied: "Access was not granted on Google's page, so nothing changed.",
    google_exchange_failed: "Google could not finish the connection. Try again.",
    google_id_token_invalid: "Google's answer could not be verified. Try again.",
    google_account_in_use: "This Google account is already linked to another archive account.",
    google_account_disabled:
      "The archive account linked to this Google account is disabled. Ask the administrator.",
    google_session_mismatch:
      "You were signed in as someone else when Google answered. Sign in again and retry.",
    google_no_refresh_token:
      "Google did not grant lasting access. Remove this archive under Third-party apps in your Google account, then connect again.",
    google_not_configured: "Google is not set up on this archive. Ask the administrator.",
    google_sign_in_throttled: "Too many Google sign-in attempts. Wait a few minutes and try again.",
    google_unreachable: "Google could not be reached just now. Try again in a moment.",
    unknown: "The Google step did not complete. Try again.",
    dismiss: "Dismiss",
  },
  signIn: {
    or: "or",
    button: "Sign in with Google",
    opening: "Opening Google…",
  },
};
