// A recipe's own page, made from lambda/recipe_page.html.
const KAIADS_PUBLISHER = '91b81d86-37cf-4a2f-a895-111efa5b36bb';
const KAIADS_APP = 'ellisrecipes';
const KAIADS_SLOT = 'topbar';
function removeAds() {
    Array.from(document.getElementsByClassName('nav-selectable-ad')).forEach((el) => el.remove());
}
// Shown until an ad loads, and left there if none does.
function showAdPlaceholder() {
    const el = document.createElement('div');
    el.className = 'nav-selectable-ad';
    el.setAttribute('tabindex', '-1');
    const img = document.createElement('img');
    img.src = '/img/placeholder-ad.png';
    img.alt = 'Another app by elliscode';
    el.appendChild(img);
    document.getElementById('ad-container').appendChild(el);
}
function displayAd() {
    showAdPlaceholder();
    if (typeof getKaiAd !== 'function') {
        return;
    }
    getKaiAd({
        publisher: KAIADS_PUBLISHER,
        app: KAIADS_APP,
        slot: KAIADS_SLOT,
        h: 60,
        w: 240,
        container: document.getElementById('ad-container'),
        onerror: (err) => console.log('No ad', err),
        onready: (ad) => {
            removeAds();
            ad.call('display', { tabindex: -1, navClass: 'nav-selectable-ad', display: 'block' });
        },
    });
}
function usePlaceholderPhoto() {
    const photo = document.getElementById('photo');
    photo.removeEventListener('error', usePlaceholderPhoto);
    photo.src = '/img/recipe-placeholder.svg';
}
const photo = document.getElementById('photo');
photo.addEventListener('error', usePlaceholderPhoto);
if (photo.complete && photo.naturalWidth === 0) {
    usePlaceholderPhoto(); // it failed before this script ran
}
bindRecipeControls();
displayAd();
showAddressChangeModal();
