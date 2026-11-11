const leadsStatus = document.getElementById("leads-status");
const waitingIndicator = document.getElementById("waiting-indicator");
const leadsList = document.getElementById("leads-list");
let checking = false;

function stopWaiting() {
  waitingIndicator.hidden = true;
}

function addRow(details, term, value) {
  const row = document.createElement("div");
  const dt = document.createElement("dt");
  dt.textContent = term;
  const dd = document.createElement("dd");
  dd.textContent = value;
  row.append(dt, dd);
  details.append(row);
}

function formatArea(lead) {
  const item = document.createElement("article");
  item.className = "lead-item";

  const endsAt = new Date(lead.window_ends_at);
  const details = document.createElement("dl");
  addRow(details, "Visitor", lead.session.slice(0, 8));
  addRow(
    details,
    "Live coordinates",
    `${lead.latitude.toFixed(6)}, ${lead.longitude.toFixed(6)}`
  );
  addRow(details, "Accuracy", `About ${Math.round(lead.accuracy)} metres`);
  addRow(details, "Position updates", String(lead.updates));
  addRow(
    details,
    "Live window",
    Date.now() < endsAt.getTime()
      ? `Live until ${endsAt.toLocaleTimeString()}`
      : `Ended at ${endsAt.toLocaleTimeString()}`
  );
  addRow(details, "Last updated", new Date(lead.shared_at).toLocaleTimeString());

  const map = document.createElement("a");
  map.className = "button full";
  map.href = `https://www.google.com/maps?q=${lead.latitude},${lead.longitude}&z=17`;
  map.target = "_blank";
  map.rel = "noopener noreferrer";
  map.textContent = "Show live location";

  item.append(details, map);
  return item;
}

function showLeads(leads) {
  stopWaiting();
  leadsList.replaceChildren(...leads.map(formatArea));
  leadsStatus.textContent = leads.length
    ? `${leads.length} live ${leads.length === 1 ? "visitor" : "visitors"}. Newest movement first.`
    : "No visitors sharing yet. This page updates automatically.";
}

async function checkLeads() {
  if (checking) return;
  checking = true;

  try {
    const response = await fetch(`/api${window.location.pathname}`, {
      headers: { Accept: "application/json" },
    });
    if (response.status === 404) {
      stopWaiting();
      leadsStatus.textContent = "This dashboard link is not valid.";
      clearInterval(pollTimer);
      return;
    }
    if (!response.ok) throw new Error("Could not check for live visitors.");

    const result = await response.json();
    showLeads(result.leads);
  } catch (error) {
    leadsStatus.textContent = "Connection interrupted. Checking again shortly…";
  } finally {
    checking = false;
  }
}

const pollTimer = setInterval(checkLeads, 5000);
checkLeads();
