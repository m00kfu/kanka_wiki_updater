// datalists.js — relation-type and entity autocomplete datalists.
import { apiCall } from './api.js';
import { state } from './state.js';

(function initDatalist() {
  var dl = document.createElement('datalist');
  dl.id = 'relationTypeDatalist';
  document.body.appendChild(dl);

  // Entity datalists — one per type + combined
  var types = ['characters', 'locations', 'organisations', 'creatures'];
  types.forEach(function (t) {
    var eDL = document.createElement('datalist');
    eDL.id = t + 'EntityDatalist';
    document.body.appendChild(eDL);
  });
  var allDL = document.createElement('datalist');
  allDL.id = 'allEntityDatalist';
  document.body.appendChild(allDL);
})();

export function populateTypeDatalist(types, allSimilar) {
  var dl = document.getElementById('relationTypeDatalist');
  if (!dl) return;
  state.knownRelationTypes = types || [];
  state.similarTypesSet = new Set();
  (allSimilar || []).forEach(function (s) {
    if (s) state.similarTypesSet.add(s);
  });

  var seen = {};
  dl.replaceChildren();
  state.knownRelationTypes.forEach(function (t) {
    dl.appendChild(makeOption(t));
    seen[t] = true;
  });
  state.similarTypesSet.forEach(function (s) {
    if (!seen[s]) {
      dl.appendChild(makeOption(s));
      seen[s] = true;
    }
  });
}

export function makeOption(value) {
  var opt = document.createElement('option');
  opt.value = value; // DOM property assignment — no HTML escaping needed
  return opt;
}

export async function loadKnownTypes() {
  try {
    var result = await apiCall('/api/known-relation-types', 'GET');
    if (result) {
      populateTypeDatalist(result.types || [], result.similar_types || []);
    }
  } catch (e) {
    /* empty datalist is fine — no race condition */
  }
}

export function populateEntityDatalists(entities) {
  var dl = document.getElementById('allEntityDatalist');
  if (!dl) return;
  dl.replaceChildren();
  entities.forEach(function (e) {
    var opt = document.createElement('option');
    opt.value = e.name; // DOM property assignment — no HTML escaping needed
    opt.setAttribute('data-entity-id', e.id);
    dl.appendChild(opt);
  });
}

export function loadEntities() {
  try {
    apiCall('/api/entities', 'GET')
      .then(function (result) {
        if (result && result.entities) {
          populateEntityDatalists(result.entities);
        }
      })
      .catch(function () {
        /* silent fail — plain text input still works */
      });
  } catch (e) {
    /* ignore */
  }
}