const $ = (id) => document.getElementById(id);
const fileInput = $("file");
const langSelect = $("lang");
const startButton = $("start");
const cancelButton = $("cancel");
const download = $("download");
const glossaryLink = $("glossary");
const bar = $("bar");
const drop = $("drop");
const statusLine = $("status");
let book;
let jobId = "";
const setRunning = (running) => {
    cancelButton.hidden = !running;
    startButton.disabled = running || !book;
};
function choose(file) {
    if (!file)
        return;
    book = file;
    drop.firstChild.textContent = file.name;
    setRunning(!cancelButton.hidden);
}
function render({ status, stage, done, total, file, failed, error, samples }) {
    const fraction = total ? done / total : 0;
    bar.value = status === "finished" ? 1 : fraction;
    const messages = {
        running: stage === "glossary"
            ? `Building glossary: part ${done + 1} of ${total}`
            : `${Math.floor(fraction * 100)}% · ${done} of ${total} passages${file && ` · ${file}`}`,
        finished: failed ? `Done. ${failed} passages were left untranslated; run again to retry.` : "Done!",
        cancelled: "Cancelled.",
        error,
    };
    statusLine.textContent = messages[status];
    $("samples").replaceChildren(...samples.map((pair) => {
        const box = document.createElement("div");
        box.className = "sample";
        // textContent, because book text must never be interpreted as HTML.
        box.append(...pair.map((text) => Object.assign(document.createElement("p"), { textContent: text })));
        return box;
    }));
}
function watch(filename) {
    const events = new EventSource(`/jobs/${jobId}/events`);
    events.onmessage = ({ data }) => {
        const state = JSON.parse(data);
        render(state);
        if (state.status === "running")
            return;
        events.close();
        setRunning(false);
        if (state.status === "finished") {
            Object.assign(download, { href: `/jobs/${jobId}/download`, download: filename, hidden: false });
            if (Object.keys(state.glossary).length) {
                const json = new Blob([JSON.stringify(state.glossary, null, 2)], { type: "application/json" });
                Object.assign(glossaryLink, {
                    href: URL.createObjectURL(json),
                    download: filename.replace(/epub$/, "glossary.json"),
                    hidden: false,
                });
            }
        }
    };
}
async function start() {
    if (!book)
        return;
    setRunning(true);
    download.hidden = true;
    glossaryLink.hidden = true;
    $("samples").replaceChildren();
    statusLine.textContent = "Uploading…";
    const lang = langSelect.value;
    const demo = $("demo").checked;
    const provider = $("provider").value;
    const compare = $("compare").checked;
    const query = new URLSearchParams({ to: lang, provider, compare: `${compare}`, demo: `${demo}` });
    const res = await fetch(`/jobs?${query}`, { method: "POST", body: book });
    const reply = await res.json();
    if (!res.ok) {
        statusLine.textContent = reply.detail;
        setRunning(false);
        return;
    }
    jobId = reply.id;
    bar.hidden = false;
    watch(`${book.name.replace(/\.epub$/i, "")}.${lang}.epub`);
}
fileInput.onchange = () => choose(fileInput.files?.[0]);
drop.ondragover = (event) => {
    event.preventDefault();
    drop.classList.add("over");
};
drop.ondragleave = () => drop.classList.remove("over");
drop.ondrop = (event) => {
    event.preventDefault();
    drop.classList.remove("over");
    choose(event.dataTransfer?.files[0]);
};
startButton.onclick = start;
cancelButton.onclick = () => fetch(`/jobs/${jobId}/cancel`, { method: "POST" });
const languages = await (await fetch("/languages")).json();
for (const [code, name] of Object.entries(languages))
    langSelect.add(new Option(name, code));
export {};
