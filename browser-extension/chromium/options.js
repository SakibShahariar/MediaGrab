const api = typeof browser !== "undefined" ? browser : chrome;
const KEY = "mediagrabHiddenFileTypes";
const DEFAULTS = ["documents"];
const ALLOWED = new Set(["documents", "images", "archives", "fonts", "other"]);
const controls = [...document.querySelectorAll("[data-hidden-type]")];
const status = document.getElementById("status");
let saveTimer = null;
function selectedTypes(){return controls.filter(input=>input.checked).map(input=>input.dataset.hiddenType).filter(value=>ALLOWED.has(value));}
async function save(){const values=selectedTypes();try{await api.storage.local.set({[KEY]:values});status.textContent="Preferences saved";}catch(error){status.textContent="Could not save preferences";console.error("MediaGrab settings save failed:",error);}}
function scheduleSave(){status.textContent="Saving…";if(saveTimer!==null)clearTimeout(saveTimer);saveTimer=setTimeout(()=>{saveTimer=null;save();},120);}
async function load(){try{const stored=await api.storage.local.get(KEY);const values=stored&&Array.isArray(stored[KEY])?stored[KEY].map(value=>value==="png"||value==="other_images"?"images":value):DEFAULTS;if(Array.isArray(stored&&stored[KEY])&&stored[KEY].some(value=>value==="png"||value==="other_images"))await api.storage.local.set({[KEY]:values});for(const input of controls)input.checked=values.includes(input.dataset.hiddenType);status.textContent="Preferences loaded";}catch(error){for(const input of controls)input.checked=DEFAULTS.includes(input.dataset.hiddenType);status.textContent="Could not load saved preferences";console.error("MediaGrab settings load failed:",error);}}
for(const input of controls)input.addEventListener("change",scheduleSave);
document.getElementById("reset").addEventListener("click",()=>{for(const input of controls)input.checked=DEFAULTS.includes(input.dataset.hiddenType);save();});
load();