# frozen_string_literal: true

Rails.application.routes.draw do
  resources :stations, only: [] do
    resources :readings, only: %i[index show update]
  end
end
