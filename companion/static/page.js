const message = document.querySelector("#message");

const format = new Intl.DateTimeFormat(undefined, {
  weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
});
for (const time of document.querySelectorAll("time")) {
  time.textContent = format.format(new Date(time.dateTime));
}

function show(text) {
  message.textContent = text;
  message.hidden = !text;
  if (text) message.scrollIntoView({ block: "center" });
}

const actions = {
  async copy(article, button) {
    await navigator.clipboard.writeText(article.querySelector(".text").textContent);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 2000);
  },

  async share(article) {
    try {
      await navigator.share({ text: article.querySelector(".text").textContent });
    } catch (error) {
      if (error.name !== "AbortError") throw error; // closing the menu is not a failure
    }
  },

  async delete(article) {
    if (!confirm("Delete this memo from the server? If your recorder has not downloaded the text yet, the text is lost.")) return;
    const response = await fetch(`/memos/${article.dataset.stem}`, { method: "DELETE" });
    if (response.status === 401) return location.reload(); // signed out: show the sign-in form
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    article.remove();
    document.querySelector("#empty").hidden = document.querySelector("article") !== null;
  },
};

for (const row of document.querySelectorAll(".actions")) {
  if (!navigator.share) row.querySelector('[data-action="share"]').remove();
  row.hidden = false;
}

document.querySelector("main").addEventListener("click", async ({ target }) => {
  const action = target.dataset.action;
  if (!action) return;
  show("");
  try {
    await actions[action](target.closest("article"), target);
  } catch {
    show(`Could not ${action} the memo. Check your connection and try again.`);
  }
});
