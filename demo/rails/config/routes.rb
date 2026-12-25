# frozen_string_literal: true

Rails.application.routes.draw do
  get '/health', to: ->(_env) { [200, { 'content-type' => 'application/json' }, ['{"ok":true}']] }

  scope format: false, constraints: { id: %r{[^/]+} } do
    get '/products', to: 'products#index'
    get '/products/:id', to: 'products#show'
    put '/favorites/:id', to: 'favorites#update'
    delete '/favorites/:id', to: 'favorites#destroy'
    get '/prices', to: 'prices#index'
    put '/prices/:id', to: 'prices#update'
    get '/cart', to: 'cart#show'
    put '/cart/items/:id', to: 'cart#update'
    delete '/cart/items/:id', to: 'cart#destroy'
    get '/quote', to: 'cart#quote'
  end
end
