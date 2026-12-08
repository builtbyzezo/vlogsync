"use strict";
const $ = id => document.getElementById(id);
const fragment = new URLSearchParams(location.hash.slice(1));
const token = fragment.get("token") ?? location.hash.slice(1);
const labels = {ready:"Ready", scanning:"Scanning", review:"Review ready", processing:"Processing", paused:"Paused",
  cancelled:"Cancelled", complete:"Complete", error:"Needs attention", interrupted:"Needs reconciliation"};
let current;
let sending = false;
let connected = false;
let refreshSequence = 0;
let noticeTimer;
let tab = "import";
let settingsDirty=false, numberDirty=false, editorMode, nextReturnCheck=0;
const editorInputs=new Map();
for (const dialog of document.querySelectorAll("dialog")) {
  const outside = event => {
    const box=dialog.getBoundingClientRect();
    return event.target===dialog && (event.clientX<box.left || event.clientX>box.right ||
      event.clientY<box.top || event.clientY>box.bottom);
  };
  let startedOutside=false;
  dialog.addEventListener("pointerdown",event=>{startedOutside=outside(event);});
  dialog.addEventListener("click",event=>{if(startedOutside && outside(event)) dialog.close();});
}
$("settings").addEventListener("input",()=>{settingsDirty=true;});
$("number-form").addEventListener("input",()=>{numberDirty=true;});

function confirmAction(message) {
  const dialog=$("confirm-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("confirm-message").textContent=message;
  dialog.returnValue="cancel";
  return new Promise(resolve=>{
    dialog.addEventListener("close",()=>resolve(dialog.returnValue==="accept"),{once:true});
    dialog.showModal();
  });
}

function notice(message) {
  $("notice").textContent = message;
  $("notice").hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { $("notice").hidden = true; }, 6900);
}

async function request(path, data) {

  let response;
  try {
    response = await fetch("/api/" + path, {
      method: data ? "POST" : "GET",
      headers: {"X-VlogSync":token, ...(data ? {"Content-Type":"application/json"} : {})},
      body: data ? JSON.stringify(data) : undefined,
      signal: AbortSignal.timeout(path.startsWith("editor-") ? 600000 : 6000)
    });
  } catch {
    throw Error(data ? "The controller did not confirm the action. Check Activity before trying again." :
      "The local controller could not be reached. Open VlogSync from its shortcut.");
  }
  const value = await response.json().catch(() => null);
  if (response.status===403) throw Error("This panel session is no longer valid. Reopen it from the VlogSync shortcut.");
  if (!value) throw Error("The controller returned an unreadable response. Reopen VlogSync.");
  if (!response.ok) throw Error(value.error);
  return value;
}

function button(label, callback) {
  const item = document.createElement("button");
  item.className = "outline";
  item.textContent = label;
  item.onclick = callback;
  return item;
}

function switchTab(name) {
  tab = name;
  for (const value of ["import","export"]) {
    $(value+"-tab").setAttribute("aria-pressed", String(value===tab));
    $(value+"-page").hidden = value!==tab;
  }
  $("review").hidden = tab!=="import" || current?.activity.status!=="review";
}

async function send(action, data={}) {
  if (sending || !connected) return;
  sending = true;
  try {
    const response = await request(action,data);
    await refresh();
    return response;
  } catch (error) {
    await refresh();
    notice(error.message);
  } finally {
    sending = false;
  }
}

function item(text) {
  const li = document.createElement("li");
  li.textContent = text;
  return li;
}

function render(s) {
  connected = true;
  current = s;
  $("settings-open").disabled = false;
  $("youtube").disabled = false;
  const a = s.activity;
  const idle = ["ready","review","complete","error","cancelled"].includes(a.status);
  for (const id of ["editor-upload","editor-sync","editor-review","auto-prepare","youtube"]) $(id).disabled=!idle;
  if (a.editor_operation && ["processing","interrupted","error"].includes(a.status))
    $("editor-review").disabled=false;
  $("auto-prepare").checked = s.settings.auto_prepare !== false;
  const retrieval=$("editor-progress");
  retrieval.hidden=editorMode!=="sync" || !a.editor_retrieval || !a.total;
  retrieval.textContent=retrieval.hidden ? "" : [`${a.done ?? 0} of ${a.total} returns checked`,a.message].filter(Boolean).join(" · ");
  const camera = s.camera ? (a.status==="processing" || a.status==="scanning" ? "Camera in use" : "Camera connected") : "Camera disconnected";
  $("camera").lastChild.textContent = " "+camera;
  $("camera").classList.toggle("connected",s.camera);
  const clearance = a.camera_clearance;
  $("camera-readiness").textContent = a.status==="processing" || a.status==="scanning" ?
    (a.operation==="Preserving camera files" ? "Checking camera format readiness…" : "") :
    !s.camera ? "" : !clearance ? "Camera format readiness hasn’t been checked." :
    (clearance.safe_to_format ? "Last check passed · Originals will be removed by formatting." :
      "Last check: format on hold") +
    (clearance.assessed ? " · "+new Date(clearance.assessed).toLocaleString() : "");
  $("clearance-message").textContent = a.operation==="Preserving camera files" && a.status==="processing" ?
    "Preserving files and checking saved coverage…" : !clearance ? "" :
    [clearance.safe_to_format ? "Safe to format under the merged-export policy. Formatting removes original recordings." : "Format clearance unavailable",
     ...(!clearance.safe_to_disconnect && clearance.disconnect_status ? [clearance.disconnect_status] : []),
     ...(clearance.issues ?? []),
     ...[["missing","Missing recordings"],["changed","Changed recordings"],["extra","Uncovered recordings"],
          ["missing_strong_content_proof","Missing content evidence"]]
       .filter(([key])=>clearance[key]?.length).map(([key,label])=>label+": "+clearance[key].join(", "))].join(" · ");
  $("next").textContent = "Vlog "+s.numbering.next_number;
  $("scan").disabled = !s.camera || (!["ready","review","complete","error"].includes(a.status) || a.status==="error" && Boolean(a.run));
  $("edit-number").disabled = (!["ready","complete","error"].includes(a.status) || a.status==="error" && Boolean(a.run));
  $("status").className = "status "+a.status;
  $("status").textContent = a.status==="error" && a.resume_available ? "Recoverable hold" :
    labels[a.status] ?? "Check operation";
  const stages = [
    `${a.submitted}/${a.total} submitted`,
    `${a.rendered}/${a.total} rendered files found`,
    `${a.verified}/${a.total} verified locally`,
    `${a.delivered}/${a.total} delivered`,
    `${a.editor_prepared}/${a.editor_total} editor projects prepared`
  ];
  $("activity-message").textContent = [
    a.operation, a.status==="processing" && a.vlog ? "Queued Vlog "+a.vlog+" "+a.role : "",
    a.editor_retrieval && a.total ? `${a.done ?? 0}/${a.total} returns checked` :
      a.total && a.submitted!==undefined ? stages.join(" · ") :
      a.total ? `${a.completed} complete · ${a.remaining} remaining` : "",
    a.failed ? `${a.failed} failed exports` : "",
    a.holds?.length ? `${a.holds.length} outputs held for review` : "",
    a.message
  ].filter(Boolean).join(" · ") || "Ready to scan recordings.";
  $("progress").hidden = !a.total || !["processing","paused","complete","error"].includes(a.status);
  $("progress").max = a.total || 1;
  $("progress").value = a.done || 0;
  $("progress").title = a.editor_retrieval ? "Editor returns checked" : "Locally verified exports";
  $("progress").setAttribute("aria-label",$("progress").title);
  $("mode").textContent = s.native_pilot ? "Disposable native pilot · "+s.version : s.demo ? "Isolated demo · "+s.version : s.version;
  $("review").hidden = tab!=="import" || a.status!=="review";
  if (a.status==="review") {
    $("review-info").textContent = s.held.length ? "Resolve the exceptions before approving this chronological batch." :
      s.projects.length ? "Confirm the dates and outputs below." : "No new imports were found for this preview.";
    const rows = s.projects.map(p => item(
      [p.vlog_number ? "Vlog "+p.vlog_number : p.proposed_number ? "Proposed Vlog "+p.proposed_number : null,
        p.date,p.clips+" recordings",
        p.external_count ? p.external_count+" extra" : null,
        p.landscape_count ? p.landscape_count+" rotate to landscape" : null,
        "Needs "+p.missing.join(" and "),p.missing.length<2 ? "Existing output will be reused" : null].filter(Boolean).join(" · ")
    ));
    for (const held of s.held) {
      const row = item([held.proposed_number && "Proposed Vlog "+held.proposed_number,held.date,
        held.clips && held.clips+" recordings","Needs review"].filter(Boolean).join(" · "));
      const reasons = document.createElement("ul");
      reasons.append(...held.reasons.map(item));
      row.append(reasons);
      rows.push(row);
    }
    for (const recording of s.overnight) {
      const row = item(recording.name+" · Assign overnight recording");
      for (const day of recording.dates) {
        row.append(button(day,()=>send("assign-overnight",{name:recording.name,date:day,review:s.review})));
      }
      rows.push(row);
    }
    const completed = s.completed_dates.length || a.existing_pairs;
    if (completed) {
      const row = item("");
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = completed+" completed dates skipped";
      const dates = document.createElement("p");
      dates.textContent = s.completed_dates.join(", ");
      details.append(summary,dates);
      row.append(details);
      rows.push(row);
    }
    $("review-items").replaceChildren(...rows);
    $("approve").disabled = !s.projects.length || Boolean(s.held.length);
  }
  const controls = $("controls");
  const controlKey = JSON.stringify([a.status,a.phase,a.run,a.retryable,a.resume_available,Boolean(s.issue)]);
  if (controls.dataset.key!==controlKey) {
    controls.dataset.key=controlKey;
    controls.replaceChildren();
    if (a.status==="processing" && a.run && a.phase!=="editor-preparation") {
      controls.append(button("Pause",()=>send("pause")),
        button("Cancel",async()=>{ if (await confirmAction("Cancel new submissions? The controller will preserve its current progress.")) send("cancel"); }));
    }
    if (a.resume_available || (s.demo && a.status==="paused"))
      controls.append(button("Resume approved run",()=>send("resume")));
    if (a.status==="error") for (const r of a.retryable ?? [])
      controls.append(button(`Retry Failed Exports · ${r.date} ${r.role}`,()=>send("retry",r)));
    if (s.issue) controls.append(
      button("Copy Troubleshooting Prompt for ChatGPT", async()=>{
        await navigator.clipboard.writeText("Help diagnose this VlogSync operation. Preserve original footage and saved work.\n"+JSON.stringify(current.issue,null,2));
        notice("Troubleshooting prompt copied.");
      }),
      button("Open Diagnostic Report",()=>send("diagnostic"))
    );
  }
  for (const b of document.querySelectorAll("[data-folder]")) b.disabled=!s.folders[b.dataset.folder].available;
  $("settings-save").disabled = !idle;
  $("clearance").disabled = !idle;
}
async function refresh() {
  const sequence = ++refreshSequence;
  try {
    const state = await request("state");
    if (sequence===refreshSequence) render(state);
  } catch (error) {
    if (sequence!==refreshSequence) return;
    connected = false;
    current = undefined;
    $("status").className = "status offline";
    $("status").textContent = "Controller unavailable";
    $("activity-message").textContent = error.message+" A running operation may still be active.";
    $("camera").lastChild.textContent = " Camera status unavailable";
    $("camera").classList.remove("connected");
    $("next").textContent = "—";
    $("progress").hidden = true;
    $("review").hidden = true;
    const controls=$("controls");
    controls.replaceChildren();
    delete controls.dataset.key;
    for (const id of ["scan","approve","edit-number","settings-open","settings-save","clearance","editor-upload","editor-sync","editor-review","auto-prepare","youtube"]) $(id).disabled=true;
    for (const button of document.querySelectorAll("[data-folder]")) button.disabled=true;
    for (const id of ["confirm-dialog","settings","number-dialog","editor-dialog","youtube-dialog"]) if ($(id).open) $(id).close();
  }
}
for (const name of ["import","export"]) $(name+"-tab").onclick=()=>switchTab(name);
$("scan").onclick = ()=>send("scan");
$("approve").onclick = async()=>{
  const power=current.settings.power ?? "none";
  const data={review:current.review};
  if (!current.demo && power!=="none") {
    if (!await confirmAction(`Allow Windows to ${power} after this verified run?`)) return;
    data.confirm_power=power;
  }
  send("approve", data);
};
for (const b of document.querySelectorAll("[data-folder]")) b.onclick=()=>send("folder",{key:b.dataset.folder});
$("settings-open").onclick=()=>{
  if (!current) return;
  const space = spaceSettings();
  if (!settingsDirty) {
  $("space-name").value=space.space;
  $("space-upload").value=space.upload;
  $("space-completed").value=space.completed;
  $("space-value").textContent=space.space;
  $("power").value = current.settings.power ?? "none";
  $("auto-open").checked = current.settings.auto_open ?? false;
  }
  $("clearance-message").textContent="";
  const details=$("settings-details");
  details.replaceChildren();
  function card(label, value, detail, folder) {
    const box=document.createElement(detail ? "details" : "div");
    box.className="setting-card"+(detail ? "" : " setting-row");
    const row=detail ? document.createElement("summary") : box;
    const title=document.createElement("strong"), summary=document.createElement("span");
    title.textContent=label;
    summary.textContent=value;
    row.append(title,summary);
    if (detail) {
      box.append(row);
      const long=document.createElement("p");
      long.className="path muted";
      long.textContent=detail;
      box.append(long);
      if (folder) {
        const open=button("Open folder",()=>send("folder",{key:folder}));
        open.disabled=!current.folders[folder].available;
        box.append(open);
      }
    }
    details.append(box);
  }
  card("Camera",current.camera ? "Connected" : "Disconnected","Insta360 · DCIM/Camera01");
  for (const [name,key] of [["Extra Footage","extra"],["Masters","master"],["Proxies","proxy"],["Edited Videos","edited"]]) {
    const folder=current.folders[key];
    card(name,folder.available ? folder.path.split(/[\\/]/).pop() : "Unavailable",folder.path,key);
  }
  card("Export settings","1080p / 720p","1080p HEVC master and 720p H.264 proxy. Uses the native CapCut queue.");
  card("Workspace storage",current.free_gib+" GiB free");
  $("power-value").textContent=$("power").selectedOptions[0].textContent;
  $("auto-value").textContent=$("auto-open").checked ? "On" : "Off";
  $("version").textContent=current.version;
  const music=current.settings.music_sources ?? {Spotify:"https://open.spotify.com/"};
  const musicCard=document.createElement("div");
  musicCard.append(editorDetail("Optional music discovery website"));
  const musicUrl=document.createElement("input");
  musicUrl.id="music-site"; musicUrl.type="url"; musicUrl.placeholder="https://";
  musicUrl.value=music["Music discovery"] ?? "";
  musicUrl.setAttribute("aria-label","Optional music discovery website");
  musicCard.append(musicUrl);
  details.append(musicCard);
  $("settings").showModal();
};
$("settings-save").onclick=async()=>{
  if (await send("settings",{power:$("power").value,auto_open:$("auto-open").checked,auto_prepare:$("auto-prepare").checked,space:{space:$("space-name").value,upload:$("space-upload").value,completed:$("space-completed").value},
    music_sources:{"Spotify":"https://open.spotify.com/",...($("music-site").value.trim()?{"Music discovery":$("music-site").value.trim()}:{})}})) {settingsDirty=false; $("settings").close();}
};
$("clearance").onclick=async()=>{
  await send("clearance");
};
$("edit-number").onclick=()=>{
  if (!numberDirty) {
    $("number-form").reset();
    $("number").value=current.numbering.last_assigned.number;
    $("date").value=current.numbering.last_assigned.recording_date ?? "";
  }
  $("number-dialog").showModal();
};
$("number-form").onsubmit=async event=>{
  event.preventDefault();
  if (await send("number",{number:$("number").valueAsNumber,date:$("date").value,confirm:true})) {numberDirty=false; $("number-dialog").close();}
};
if (fragment.get("view")==="export") switchTab("export");
async function poll() {
  if (!sending) {
    const previous=current?.activity.status;
    await refresh();
    if (previous==="processing" && current?.activity.status!=="processing" &&
        editorMode && $("editor-dialog").open) await editorPanel(editorMode,false);
    if (connected && editorMode==="sync" && $("editor-dialog").open &&
        ["ready","review","complete","error","cancelled"].includes(current?.activity.status) &&
        Date.now()>=nextReturnCheck) {
      nextReturnCheck=Date.now()+10000;
      await startSync(false);
    }
  }
  setTimeout(poll,2200);
}
poll();


function spaceSettings() {
  return {space:"builtbyzezo",upload:"New Vlogs ⏩",completed:"Edited ✅",...current?.settings.space};
}
$("auto-prepare").onchange=() => send("settings",{power:current.settings.power ?? "none",
  auto_open:current.settings.auto_open ?? false, auto_prepare:$("auto-prepare").checked, space:spaceSettings()});
const editorLabels={unshared:"Unshared · eligible",uncertain:"Previous submission uncertain",prepared:"Prepared locally",
  submitted:"Submission confirmed",downloaded:"Historical return", "history-held":"Needs archive verification",review:"Ready for review",approved:"Approved",triggered:"Reconcile native export",restoring:"Restore import preset",
  publishing:"Publication pending",exported:"Delivered"};
const selectedByMode={upload:new Set(),sync:new Set(),review:new Set()};
let historyOpen=false, uncertaintyOpen=false;
const uploadExceptions=new Set();

async function editorPanel(mode, open=true) {
  const dialog=$("editor-dialog");
  editorMode=mode;
  const response=await send("editor-list");
  if (!response || (!open && !dialog.open) || editorMode!==mode) return;
  const {rows,space}=response.result;
  $("editor-progress").hidden=mode!=="sync" || !current?.activity.editor_retrieval || !current?.activity.total;
  $("editor-heading").textContent={upload:"Upload to Editor",sync:"Sync CapCut Edited Vlogs",review:"Review & Export"}[mode];
  $("editor-destination").textContent=mode==="review" ? "Final delivery · Edited Videos" :
    `${space.space} / ${mode==="upload" ? space.upload : space.completed}`;
  $("editor-guide").textContent={
    upload:"Upload the prepared drafts in CapCut. Then confirm the batch here and exclude any unfinished uploads.",
    sync:"Download edits in CapCut using Keep both. Clear local matches are prepared automatically.",
    review:"Review each copy in CapCut and close it. Check the edits you approve, then export the batch."
  }[mode];
  const list=$("editor-rows"), actions=$("editor-actions"), selected=new Map(), returns=new Map();
  const run=async (name,data)=>{if(await send(name,data) && dialog.open) await editorPanel(mode,false);};
  list.replaceChildren(); actions.replaceChildren();
  const history=document.createElement("details");
  const summary=document.createElement("summary");
  const submitted=rows.filter(row=>row.state==="submitted");
  summary.textContent=`Submission history (${submitted.length})`;
  history.className="setting-card editor-history";
  history.open=historyOpen;
  history.ontoggle=()=>{historyOpen=history.open;};
  history.append(summary);
  const uncertain=document.createElement("details");
  uncertain.className="setting-card editor-history";
  uncertain.open=uncertaintyOpen;
  uncertain.ontoggle=()=>{uncertaintyOpen=uncertain.open;};
  const uncertainSummary=document.createElement("summary");
  uncertainSummary.textContent=`Historical projects to reconcile (${rows.filter(row=>row.state==="uncertain").length})`;
  uncertain.append(uncertainSummary);
  const prepared=rows.filter(row=>row.state==="prepared");
  const destination=prepared[0]?.destination ?? space;
  const batch=prepared.filter(row=>{
    const dest=row.destination ?? space;
    return dest.space===destination.space && dest.upload===destination.upload;
  });
  if (mode==="upload" && batch.length)
    $("editor-destination").textContent=`${destination.space} / ${destination.upload}`;
  const exceptions=document.createElement("details");
  exceptions.className="setting-card editor-history";
  const exceptionSummary=document.createElement("summary");
  exceptionSummary.textContent="Exclude incomplete uploads";
  exceptions.append(exceptionSummary);
  const titles=new Map();
  const selectRow=(card,row)=>{
    const pick=document.createElement("input");
    pick.type="checkbox";
    pick.setAttribute("aria-label",`Select Vlog ${row.n}`);
    pick.checked=selectedByMode[mode].has(row.n);
    pick.onchange=()=>pick.checked ? selectedByMode[mode].add(row.n) : selectedByMode[mode].delete(row.n);
    selected.set(row.n,pick);
    card.querySelector(".editor-card-head").prepend(pick);
  };
  for (const row of rows) {
    const states={upload:["unshared","uncertain","prepared","submitted"],sync:["submitted","downloaded","history-held","review"],
      review:["review","approved","triggered","restoring","publishing","exported"]};
    if (!states[mode].includes(row.state)) continue;
    const card=document.createElement("section"); card.className="setting-card editor-card";
    const head=document.createElement("div"); head.className="editor-card-head";
    const name=document.createElement("strong"); name.textContent=`Vlog ${row.n}`;
    const state=document.createElement("span"); state.textContent=editorLabels[row.state] ?? row.state;
    head.append(name,state); card.append(head);
    const controls=document.createElement("div"); controls.className="controls"; card.append(controls);
    if (mode==="upload") {
      if (row.state==="uncertain") controls.append(button("Mark unshared",async()=>{
        if(await confirmAction(`I checked Space and Vlog ${row.n} has no previous submission.`))
          run("editor-mark-unshared",{n:row.n,checked_space:true});
      }),button("Record existing submission",async()=>{
        if(await confirmAction(`Confirm Vlog ${row.n} already finished uploading to ${space.space} / ${space.upload}?`))
          run("editor-submitted",{n:row.n,confirmed:true});
      }));
      if (row.state==="prepared" && batch.includes(row)) {
        const label=document.createElement("label"), pick=document.createElement("input");
        pick.type="checkbox"; pick.checked=uploadExceptions.has(row.n);
        pick.onchange=()=>pick.checked ? uploadExceptions.add(row.n) : uploadExceptions.delete(row.n);
        label.append(pick,`Vlog ${row.n} is incomplete`); exceptions.append(label);
      }
    }
    if (mode==="sync" && ["submitted","downloaded","history-held"].includes(row.state)) {
      const options=row.local_returns ?? [];
      if (options.length===1) card.append(editorDetail(options[0]));
      if (!options.length) card.append(editorDetail("Waiting for the completed local download."));
      if (options.length>1 || (options.length===1 && row.retrieval_error)) selectRow(card,row);
      if (options.length>1) {
        const picker=document.createElement("select");
        picker.setAttribute("aria-label",`Returned revision for Vlog ${row.n}`);
        picker.append(new Option("Choose the returned revision",""));
        for (const name of options) picker.append(new Option(name,name));
        const key=`return-${row.n}`;
        picker.value=editorInputs.get(key) ?? "";
        picker.onchange=()=>editorInputs.set(key,picker.value);
        controls.append(picker);
        returns.set(row.n,picker);
      }
      if (row.retrieval_error) card.append(editorDetail(row.retrieval_error));
    }
    if (mode==="review" && ["review","approved"].includes(row.state)) {
      if (row.working) card.append(editorDetail(row.working));
      card.append(editorDetail(row.master_verified ? "1080p master verified" : "Master verification unavailable"));
      const title=document.createElement("input");
      const key=`title-${row.n}-${row.revision}`;
      title.value=editorInputs.get(key) ?? row.title ?? `Vlog ${row.n}`;
      title.maxLength=80; title.setAttribute("aria-label",`Final video title for Vlog ${row.n}`);
      controls.append(button("Open in CapCut",()=>send("editor-open",{n:row.n})),title);
      if (!current.demo && !row.export_hold) {
        const music=document.createElement("details");
        const summary=document.createElement("summary");
        summary.textContent=row.soundtrack_label ? "Replacement music" : "Original Music";
        const body=document.createElement("div");
        music.append(summary,body);
        music.addEventListener("toggle",async()=>{
          if (!music.open || body.childElementCount) return;
          const result=await send("editor-music-list",{n:row.n});
          if (!result) return;
          if (row.soundtrack_label) {
            body.append(editorDetail(row.soundtrack_label),
              button("Preview in CapCut",()=>send("editor-open",{n:row.n})),
              button("Undo replacement",()=>run("editor-music-undo",{n:row.n,revision:row.revision})));
            return;
          }
          for(const [label,url] of Object.entries(result.shortcuts)) {
            try { if(new URL(url).protocol!=="https:") continue; } catch { continue; }
            const link=document.createElement("a");
            link.textContent=label;
            link.href=url; link.target="_blank"; link.rel="noopener noreferrer";
            body.append(link,document.createTextNode(" "));
          }
          if (!result.tracks.length) {
            body.append(editorDetail("No separately editable soundtrack was found."));
            return;
          }
          const select=document.createElement("select");
          select.setAttribute("aria-label","Original soundtrack to replace");
          select.append(new Option("Choose the soundtrack", ""));
          for(const track of result.tracks)
            select.append(new Option(`${track.name} (${track.placements} placements)`,track.id));
          body.append(select,button("Replace Music",async()=>{
            if (!select.value) return notice("Choose the soundtrack you want to replace.");
            const file=await send("editor-music-pick",{n:row.n});
            if (file?.path) await run("editor-music-replace",
              {n:row.n,material:select.value,path:file.path,revision:row.revision});
          }));
        });
        card.append(music);
      }
      titles.set(row.n,{title,revision:row.revision});
      if (row.export_hold) card.append(editorDetail(row.export_hold));
      if (row.master_verified && !row.export_hold) selectRow(card,row);
      const pick=selected.get(row.n);
      if(pick) pick.setAttribute("aria-label",`Approve reviewed Vlog ${row.n} for export`);
      title.oninput=()=>{editorInputs.set(key,title.value);};
    }
    (mode==="upload" && row.state==="submitted" ? history :
      mode==="upload" && row.state==="uncertain" ? uncertain : list).append(card);
  }
  if (!list.childElementCount) list.append(editorDetail("No projects at this step."));
  if (mode==="upload") {
    if (batch.length) list.append(exceptions);
    if (uncertain.childElementCount>1) list.append(uncertain);
    list.append(history);
  }
  const numbers=()=>[...selected].filter(([,pick])=>pick.checked && !pick.disabled).map(([n])=>n);
  if (mode==="upload") {
    const eligible=rows.filter(row=>row.state==="unshared").map(row=>row.n);
    if (eligible.length) actions.append(button(`Prepare all eligible (${eligible.length})`,()=>run("editor-prepare",{numbers:eligible})));
    if (batch.length) actions.append(button("Confirm completed uploads",()=>{
      const numbers=batch.filter(row=>!uploadExceptions.has(row.n)).map(row=>row.n);
      if (!numbers.length) return notice("No completed uploads selected.");
      run("editor-confirm-batch",{numbers,confirmed:true});
    }));
  }
  if (mode==="sync") {
    actions.append(button("Check for returns",()=>startSync(false)));
    if (selected.size) actions.append(button("Prepare selected exceptions",async()=>{
      const picks=numbers().map(n=>({n,returned:returns.get(n)?.value || undefined}));
      if (picks.some(p=>returns.has(p.n) && !p.returned)) return notice("Choose a revision for each ambiguous return.");
      if (picks.length) await send("editor-retrieve-batch",{picks});
    }));
  }
  if (mode==="review" && selected.size) actions.append(button("Approve & export selected",async()=>{
    const picks=numbers().map(n=>({n,title:titles.get(n).title.value,revision:titles.get(n).revision}));
    if (picks.length && await send("editor-approve-export",{picks,confirmed:true})) dialog.close();
  }));
  if (mode==="review" && rows.some(row=>["triggered","restoring","publishing"].includes(row.state)))
    actions.append(button("Reconcile saved export",()=>send("editor-resume")));
  if (!dialog.open && open) dialog.showModal();
}
function editorDetail(value) {
  const text=document.createElement("p"); text.className="muted"; text.textContent=value; return text;
}
$("editor-upload").onclick=()=>editorPanel("upload");
async function startSync(open=true) {
  nextReturnCheck=Date.now()+10000;
  await editorPanel("sync",open);
  if ($("editor-dialog").open && editorMode==="sync") await send("editor-sync");
}
$("editor-sync").onclick=()=>startSync();
$("editor-review").onclick=()=>editorPanel("review");
function youtubeFields(values, compact=false) {
  const box=document.createElement("div");
  box.className="settings-list";
  const fields={};
  function input(key,label,type,choices) {
    const row=document.createElement("label");
    row.textContent=label+" ";
    const el=document.createElement(choices?"select":type==="textarea"?"textarea":"input");
    if (choices) for(const [v,t] of choices) el.append(new Option(t,v));
    else if (type!=="textarea") el.type=type;
    const value=values[key];
    el.value=Array.isArray(value)?value.join(", "):value==null?"":String(value);
    row.append(el); box.append(row); fields[key]=el;
  }
  input("title",compact?"Title override":"Default title","text");
  input("description",compact?"Description override":"Description","textarea");
  input("tags",compact?"Tags override":"Tags (comma separated)","text");
  input("category","Category ID","text");
  input("made_for_kids","Made for kids","select",[["","Choose"],["false","No"],["true","Yes"]]);
  input("synthetic","Requires altered-content disclosure","select",[["","Choose"],["false","No"],["true","Yes"]]);
  input("license","License","select",[["youtube","Standard YouTube"],["creativeCommon","Creative Commons"]]);
  for(const [key,label] of [["embeddable","Allow embedding"],["public_stats","Public statistics"]])
    input(key,label,"select",[["true","Yes"],["false","No"]]);
  function read() {
    const out={};
    for(const [k,e] of Object.entries(fields)) {
      const v=e.value;
      if (compact && v===String(values[k]??"") && k!=="tags") continue;
      if (compact && k==="tags" && v===(values.tags??[]).join(", ")) continue;
      if (["made_for_kids","synthetic","embeddable","public_stats"].includes(k)) out[k]=v===""?null:v==="true";
      else out[k]=k==="tags"?v.split(",").map(s=>s.trim()).filter(Boolean):v;
    }
    return out;
  }
  return {box,read};
}

async function youtubeDialog() {
  const info=(await send("youtube-list"))?.result;
  if(!info) return;
  const dialog=$("youtube-dialog"), body=$("youtube-body");
  body.replaceChildren();
  body.append(editorDetail(info.channel
      ? `${info.channel.title} · ${info.channel.id}`
      : "Channel disconnected. Local review is available. Connect a Desktop OAuth client to authorize uploads."));
  const progress=info.progress;
  if(progress.state!=="idle") {
    const detail=progress.message??(progress.filename
        ? `${progress.filename} · ${Math.round(100*progress.accepted_bytes/progress.total)}% acknowledged`
        : `Worker status: ${progress.state}`);
    body.append(editorDetail(detail));
  }
  const dates=document.createElement("div"), fields={};
  for(const [name,label,type,value] of [["date","Start date","date",""],["time","Daily time","time","18:00"],
      ["timezone","Time zone","text",Intl.DateTimeFormat().resolvedOptions().timeZone]]) {
    const l=document.createElement("label"), e=document.createElement("input");
    l.textContent=label+" "; e.type=type; e.value=value; l.append(e); dates.append(l); fields[name]=e;
  }
  body.append(dates);
  const prefs=document.createElement("details"), prefLabel=document.createElement("summary");
  prefLabel.textContent="Upload defaults"; prefs.append(prefLabel);
  const global=youtubeFields(info.defaults);
  prefs.append(global.box,button("Save defaults",()=>send("youtube-save-defaults",{defaults:global.read()})));
  body.append(prefs);
  const list=document.createElement("div"); list.className="settings-list";
  const selected=[];
  for(const file of info.files) {
    const card=document.createElement("details");card.className="setting-card";
    const heading=document.createElement("summary"), pick=document.createElement("input");
    pick.type="checkbox"; pick.setAttribute("aria-label",`Select ${file.name}`);
    pick.addEventListener("click",e=>e.stopPropagation()); heading.append(pick,document.createTextNode(file.name));
    const custom=youtubeFields(info.defaults,true), thumb=document.createElement("select");
    thumb.setAttribute("aria-label",`Thumbnail for ${file.name}`);
    thumb.append(new Option("No thumbnail",""));
    for(const n of info.images) thumb.append(new Option(n,n));
    thumb.value=file.thumbnail??"";
    card.append(heading,thumb);
    if(file.thumbnails.length>1) card.append(editorDetail("Multiple matching thumbnails. Choose one if needed."));
    card.append(custom.box); list.append(card);
    selected.push({file,pick,thumb,custom});
  }
  if(!info.files.length) list.append(editorDetail("No eligible MP4 files in Edited Videos."));
  body.append(list);
  if(selected.length) body.append(button("Select all",()=>selected.forEach(x=>x.pick.checked=true)));
  function slotSpec() {return Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v.value]));}
  async function review(action,payload) {
    const data=(await send(action,{...slotSpec(),...payload}))?.result;
    if(!data) return;
    const plan=data.review, schedule=plan.mode==="public schedule";
    body.replaceChildren();
    body.append(editorDetail(plan.channel? `Channel ${plan.channel}` : "Offline review. Channel schedule conflicts are unverified."));
    body.append(editorDetail(schedule?"This approval will schedule public release on the dates below.":"This approval uploads private videos only. Suggested release times require separate approval."));
    for(const row of (schedule?plan.rows:plan.videos)) {
      const card=document.createElement("div");card.className="setting-card";
      const at=new Intl.DateTimeFormat(undefined,{dateStyle:"medium",timeStyle:"short",timeZone:plan.timezone})
        .format(new Date(row.publish_at??row.slot));
      card.append(editorDetail(`${row.metadata?.title??row.title} · ${at} (${plan.timezone})`));
      if(!schedule) {
        card.append(editorDetail(`${row.name} · ${row.thumbnail??"No thumbnail"} · private`));
        const more=document.createElement("details"), label=document.createElement("summary");
        label.textContent="Review metadata";more.append(label,editorDetail(row.metadata.description || "No description"),
          editorDetail(row.metadata.tags.join(", ") || "No tags"),
          editorDetail(`Category ${row.metadata.category} · ${row.metadata.license} · Made for kids: ${row.metadata.made_for_kids?"yes":"no"} · Altered content: ${row.metadata.synthetic?"yes":"no"} · Embedding: ${row.metadata.embeddable?"on":"off"} · Public stats: ${row.metadata.public_stats?"on":"off"}`));
        card.append(more);
      } else card.append(editorDetail(`YouTube ID ${row.video_id} · ${row.old.publishAt?"Reschedule":"New schedule"}`));
      body.append(card);
    }
    if(info.live && plan.channel) {
      const term=schedule?"SCHEDULE PUBLIC":"UPLOAD PRIVATE";
      const phrase=document.createElement("input");
      phrase.placeholder=term; phrase.setAttribute("aria-label",`Type ${term} to authorize`);
      const check=document.createElement("input");check.type="checkbox";
      if(schedule) {
        const label=document.createElement("label");label.append(check,document.createTextNode(" I reviewed processing, rights, copyright and visibility checks in YouTube Studio for every video."));
        body.append(label);
      }
      body.append(phrase,button(schedule?"Authorize public schedule":"Authorize private upload",async()=>{
        if(phrase.value!==term || (schedule&&!check.checked)) return notice("Confirm the exact action first.");
        if(await send(schedule?"youtube-authorize-schedule":"youtube-authorize-private",
                      {key:data.key,phrase:phrase.value,studio_reviewed:check.checked})) await youtubeDialog();
      }));
    }
    body.append(button("Back",youtubeDialog));
  }
  body.append(button("Review private upload batch",()=>review("youtube-preview",{
    defaults:global.read(),
    videos:selected.filter(x=>x.pick.checked).map(x=>({name:x.file.name,thumbnail:x.thumb.value,metadata:x.custom.read()}))
  })));
  if(info.jobs.length) {
    const box=document.createElement("details"), label=document.createElement("summary");
    label.textContent="Uploaded videos and scheduling";box.append(label);
    const jobs=[];
    for(const job of info.jobs) {
      const row=document.createElement("label"), pick=document.createElement("input");pick.type="checkbox";
      row.append(pick,document.createTextNode(` ${job.filename} · ${job.video_id} · ${job.confirmed_slot??job.processing??"processing"}`));
      box.append(row);jobs.push({job,pick});
    }
    box.append(button("Review public schedule or reschedule",()=>review("youtube-schedule-preview",{
      jobs:jobs.filter(x=>x.pick.checked).map(x=>x.job.key)
    })));body.append(box);
  }
  if(info.can_resume && info.channel && info.live &&
     (info.progress.state!=="complete" || info.progress.results?.some(r=>r.thumbnail_pending||r.processing!=="succeeded")))
    body.append(button("Resume or refresh approved batch",async()=>{if(await send("youtube-resume")) await youtubeDialog();}));
  body.append(button("Refresh status",youtubeDialog));
  if(!dialog.open) dialog.showModal();
}
$("youtube").onclick=youtubeDialog;
