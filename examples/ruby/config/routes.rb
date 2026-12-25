# frozen_string_literal: true

Rails.application.routes.draw do
  get '/scale/:n', to: 'numbers#scale'
  get '/step/:n', to: 'numbers#step'
end
