# frozen_string_literal: true

# Arithmetic examples for source discovery.
class NumbersController < ApplicationController
  def scale
    x = params[:n].to_i
    render json: { value: (x + 2) * 3 }
  end

  def step
    if params[:n].to_i >= 5
      render json: { active: true }
    else
      render json: { active: false }
    end
  end
end
