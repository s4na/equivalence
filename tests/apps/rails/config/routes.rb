# frozen_string_literal: true

Rails.application.routes.draw do
  get '/quotes/:units', to: 'quotes#show'
  get '/availability/:units', to: 'quotes#availability'
end
