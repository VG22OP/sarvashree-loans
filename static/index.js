const loanAmount = document.getElementById("loan-amount");
const interestRate = document.getElementById("interest-rate");
const loanTenure = document.getElementById("loan-tenure");
const emiResult = document.getElementById("emi-result");
const totalInterest = document.getElementById("total-interest");
const totalPayment = document.getElementById("total-payment");
const gateStatus = document.getElementById("gate-status");
const gateRetry = document.getElementById("gate-retry");
const areaToast = document.getElementById("area-toast");

const inr = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  maximumFractionDigits: 0,
});

function calculateEmi(principal, annualRatePercent, years) {
  const months = Math.round(years * 12);
  if (months <= 0) return 0;
  const monthlyRate = annualRatePercent / 12 / 100;
  if (monthlyRate === 0) return principal / months;
  const factor = Math.pow(1 + monthlyRate, months);
  return (principal * monthlyRate * factor) / (factor - 1);
}

function updateEmi() {
  const principal = Number(loanAmount.value);
  const rate = Number(interestRate.value);
  const years = Number(loanTenure.value);
  const months = Math.round(years * 12);
  const emi = calculateEmi(principal, rate, years);
  const total = emi * months;

  emiResult.textContent = `${inr.format(Math.round(emi))} per month`;
  totalInterest.textContent = inr.format(Math.max(Math.round(total - principal), 0));
  totalPayment.textContent = inr.format(Math.round(total));
}

for (const input of [loanAmount, interestRate, loanTenure]) {
  input.addEventListener("input", updateEmi);
}
updateEmi();

const SESSION_KEY = "sarvashree-live-session";
const SEND_INTERVAL_MS = 10000;
let toastTimer;

function newId() {
  const suffix = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  return crypto.randomUUID ? crypto.randomUUID() : `id-${suffix}`;
}

function getAreaSession() {
  try {
    let id = sessionStorage.getItem(SESSION_KEY);
    if (!id) {
      id = newId();
      sessionStorage.setItem(SESSION_KEY, id);
    }
    return id;
  } catch (error) {
    return newId();
  }
}

// A fresh visit id on every page load: reopening the site resets the hour.
const visitId = newId();

function showAreaStatus(message) {
  areaToast.textContent = message;
  areaToast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    areaToast.hidden = true;
  }, 6000);
}

function unlockSite() {
  document.body.classList.add("granted");
}

let lastSentAt = 0;
let pendingPosition = null;
let sendTimer = null;
let announcedLive = false;
let watchId = null;

function queueAreaUpdate(position) {
  pendingPosition = position;
  const elapsed = Date.now() - lastSentAt;
  if (elapsed >= SEND_INTERVAL_MS) {
    sendAreaUpdate();
  } else if (!sendTimer) {
    sendTimer = setTimeout(sendAreaUpdate, SEND_INTERVAL_MS - elapsed);
  }
}

async function sendAreaUpdate() {
  sendTimer = null;
  if (!pendingPosition) return;
  const { latitude, longitude, accuracy } = pendingPosition.coords;
  pendingPosition = null;
  lastSentAt = Date.now();

  try {
    const response = await fetch("/api/area", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        latitude,
        longitude,
        accuracy,
        session: getAreaSession(),
        visit: visitId,
      }),
    });
    if (!response.ok) {
      const result = await response.json().catch(() => ({}));
      throw new Error(result.error || "Your live location could not be shared.");
    }

    const result = await response.json();
    if (result.status === "window_ended") {
      if (watchId !== null) navigator.geolocation.clearWatch(watchId);
      watchId = null;
      showAreaStatus("Your one-hour live window has ended. Reopen the site to start a new one.");
      return;
    }

    unlockSite();
    if (!announcedLive) {
      announcedLive = true;
      showAreaStatus("Sharing your live location for the next hour. Close this page any time to stop.");
    }
  } catch (error) {
    showAreaStatus(`${error.message} Live updates paused.`);
  }
}

function handleAreaError(error) {
  if (error.code === error.PERMISSION_DENIED) {
    gateStatus.textContent =
      "Location permission is required to enter this site. Tap the location or lock icon in your browser’s address bar, choose Allow, then press Try again.";
  } else if (error.code === error.TIMEOUT) {
    gateStatus.textContent = "Looking for your location…";
  } else {
    gateStatus.textContent =
      "Your location is unavailable right now. Keep this page open; we will keep trying.";
  }
}

function startLiveTracking() {
  if (!navigator.geolocation) {
    gateStatus.textContent = "This browser does not support location sharing.";
    return null;
  }
  gateStatus.textContent = "Waiting for your browser’s permission prompt…";
  return navigator.geolocation.watchPosition(queueAreaUpdate, handleAreaError, {
    enableHighAccuracy: true,
    timeout: 15000,
    maximumAge: 0,
  });
}

gateRetry.addEventListener("click", () => {
  if (watchId !== null) navigator.geolocation.clearWatch(watchId);
  watchId = startLiveTracking();
});

watchId = startLiveTracking();
