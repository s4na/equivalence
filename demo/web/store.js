const $ = id => document.getElementById(id)
const yen = value => '¥' + value.toLocaleString('en-US')
const goods = new Map()
let page = 1, filters = new URLSearchParams(), busy = false
let cart = { items: [] }

function append(parent, tag, text) {
  const element = document.createElement(tag)
  element.textContent = text
  parent.append(element)
  return element
}

// Preserve array order, but ignore object key order when comparing parsed JSON.
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical)
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]))
  }
  return value
}

async function request(path, method = 'GET', quantity) {
  const headers = { 'X-Member-Id': $('member').value }
  const body = quantity === undefined ? undefined : JSON.stringify({ quantity })
  if (body) headers['Content-Type'] = 'application/json'
  const results = await Promise.all(['rails', 'go'].map(async backend => {
    try {
      const response = await fetch('/' + backend + path, {
        method, headers, body, cache: 'no-store', signal: AbortSignal.timeout(12000)
      })
      const result = { status: response.status, cache: response.headers.get('X-Cache') }
      try {
        return { ...result, json: canonical(await response.json()) }
      } catch {
        return { ...result, error: 'Invalid JSON' }
      }
    } catch {
      return { error: 'No response' }
    }
  }))
  const [rails, go] = results
  let problem = rails.error || go.error
  if (!problem) {
    if (rails.status !== go.status || JSON.stringify(rails.json) !== JSON.stringify(go.json)) {
      problem = 'Responses differ'
    } else if (rails.status !== 200) {
      problem = 'HTTP ' + rails.status
    }
  }
  const row = append($('requests'), 'details', '')
  append(row, 'summary', `${problem || 'Match'} · ${method} ${path}`)
  if (body) append(row, 'code', body)
  results.forEach(({ status, cache, json, error }, index) => {
    const service = index ? 'Go' : 'Rails'
    append(row, 'b', `${service} · ${status ?? '—'}${cache ? ' · X-Cache ' + cache : ''}`)
    append(row, 'pre', error || JSON.stringify(json, null, 2))
  })
  if (problem) {
    row.open = true
    throw new Error(problem)
  }
  return rails.json
}

// Serialize user actions. Never continue a sequence after a partial or mismatched write.
async function run(action) {
  if (busy) return
  busy = true
  $('member').disabled = $('coupon').disabled = $('inspect').disabled = $('filters').disabled = true
  $('monitor').className = ''
  $('requests').replaceChildren()
  $('status').textContent = 'Comparing responses…'
  try {
    await action()
    const count = $('requests').childElementCount
    $('status').textContent = count + (count === 1 ? ' match' : ' matches')
    $('monitor').className = 'match'
    busy = false
    $('member').disabled = $('coupon').disabled = $('filters').disabled = false
  } catch (error) {
    $('details').close()
    $('monitor').className = 'failed'
    $('status').textContent = error.message + '. '
    append($('status'), 'a', 'Reload').href = '/'
    document.querySelector('main').inert = true
  } finally {
    $('inspect').disabled = false
  }
}

function showDetails(data) {
  $('product').replaceChildren(card(data, true))
  const stock = $('stock')
  stock.replaceChildren()
  append(stock, 'b', data.stock + ' in stock')
  append(stock, 'span', data.engraving ? 'Engraving available' : 'No engraving')
  const options = data.variants.filter(variant => variant.size || variant.ruling)
  if (options.length) {
    for (const variant of options) {
      const name = [variant.size, variant.ruling].filter(Boolean).join(' · ')
      append(stock, 'span', name)
      append(stock, 'span', variant.stock ? variant.stock + ' available' : 'Sold out')
    }
    append(stock, 'small', 'Cart quantities apply to the whole product.')
  }
  $('reviews').replaceChildren()
  append($('reviews'), 'b', data.reviews.length ? 'Reviews' : 'No reviews yet')
  for (const review of data.reviews) append($('reviews'), 'p', review.rating + '/5 · ' + review.body)
  $('details').showModal()
}

function card(item, detail = false) {
  goods.set(item.id, item)
  const product = $('card').content.firstElementChild.cloneNode(true)
  const find = selector => product.querySelector(selector)
  find('.art use').setAttribute('href', '#art' + item.id)
  find('b').textContent = item.name
  find('.maker').textContent = item.brand + ' · ' + item.review_count + (item.review_count === 1 ? ' review' : ' reviews')
  find('.view').disabled = detail
  find('.view').onclick = () => run(async () => showDetails(await request('/products/' + item.id)))
  const heart = find('.like')
  heart.setAttribute('aria-label', 'Favorite ' + item.name)
  heart.setAttribute('aria-pressed', item.favorite)
  heart.onclick = () => run(async () => {
    const { favorite } = await request('/favorites/' + item.id, item.favorite ? 'DELETE' : 'PUT')
    item.favorite = favorite
    heart.setAttribute('aria-pressed', favorite)
    if (detail) await catalog()
  })
  find('.price').textContent = yen(item.price)
  const add = find('.add')
  const current = cart.items.find(line => line.id === item.id)?.quantity ?? 0
  if (current >= item.stock) {
    add.textContent = item.stock ? 'All in cart' : 'Sold out'
    add.disabled = true
  }
  if (!add.disabled) add.setAttribute('aria-label', 'Add ' + item.name + ' to cart')
  add.onclick = () => run(async () => {
    await change(item.id, current + 1)
    $('details').close()
  })
  return product
}

async function catalog() {
  const params = new URLSearchParams(filters)
  params.set('page', page)
  params.set('per_page', 6)
  const result = await request('/products?' + params)
  $('total').textContent = result.total + (result.total === 1 ? ' item' : ' items')
  $('products').replaceChildren(...result.items.map(item => card(item)))
  if (!result.total) append($('products'), 'p', 'No products match. Try another search or clear all filters.')
  const pages = Math.ceil(result.total / result.per_page)
  $('pages').hidden = pages < 2
  $('page').textContent = `${page} / ${pages}`
  $('prev').disabled = page <= 1
  $('next').disabled = page >= pages
}

async function quote() {
  const values = await request($('coupon').checked ? '/quote?coupon=SAVE10' : '/quote')
  $('quote').replaceChildren()
  for (const [key, label] of Object.entries({
    subtotal: 'Subtotal', member_discount: 'Member discount', coupon_discount: 'Coupon',
    tax: 'Tax', shipping: 'Delivery', total: 'Total'
  })) {
    append($('quote'), 'dt', label)
    append($('quote'), 'dd', (values[key] && key.endsWith('discount') ? '−' : '') + yen(values[key]))
  }
}

async function basket() {
  $('items').replaceChildren()
  if (!cart.items.length) append($('items'), 'p', 'Your cart is empty.')
  $('count').textContent = cart.items.reduce((sum, line) => sum + line.quantity, 0)
  for (const { id, quantity, line_total } of cart.items) {
    const item = goods.get(id) ?? await request('/products/' + id)
    goods.set(id, item)
    const row = append($('items'), 'div', '')
    append(row, 'b', item.name)
    append(row, 'span', yen(line_total))
    const adjust = (by, text, label) => {
      const button = append(row, 'button', text)
      button.setAttribute('aria-label', label + ' ' + item.name)
      button.onclick = () => run(() => change(id, quantity + by))
      return button
    }
    adjust(-1, '−', 'Decrease')
    append(row, 'span', quantity)
    adjust(1, '+', 'Increase').disabled = quantity >= item.stock
    adjust(-quantity, 'Remove', 'Remove')
  }
  await quote()
}

async function change(id, quantity) {
  const path = '/cart/items/' + id
  cart = quantity ? await request(path, 'PUT', quantity) : await request(path, 'DELETE')
  await catalog()
  await basket()
}

function load() {
  run(async () => {
    cart = await request('/cart')
    await catalog()
    await basket()
  })
}

$('member').onchange = load
$('coupon').onchange = () => run(quote)
$('inspect').onclick = () => $('responses').showModal()
for (const button of document.querySelectorAll('.close')) button.onclick = () => button.parentElement.close()
function browse(category = filters.get('category')) {
  // Snapshot the controls before run() disables them. Paging reuses this search.
  const fields = new FormData($('search'))
  run(() => {
    filters = new URLSearchParams()
    for (const [name, value] of fields) {
      if (value.trim()) filters.set(name, value.trim())
    }
    if (category) filters.set('category', category)
    for (const tab of $('categories').children) tab.setAttribute('aria-pressed', tab.value === (category || ''))
    $('clear').hidden = !filters.size
    page = 1
    return catalog()
  })
}

$('search').onsubmit = event => {
  event.preventDefault()
  browse()
}
for (const tab of $('categories').children) tab.onclick = () => browse(tab.value)
$('filters').onchange = () => browse()
$('clear').onclick = () => {
  $('search').reset()
  browse('')
}
$('prev').onclick = () => run(() => { page--; return catalog() })
$('next').onclick = () => run(() => { page++; return catalog() })
load()
