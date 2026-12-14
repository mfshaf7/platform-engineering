# frozen_string_literal: true

require "json"
require_relative "openproject_delivery_art_custom_field_support"
require_relative "openproject_delivery_art_home_support"

RESULT_BEGIN = "__OPENPROJECT_DELIVERY_ART_VIEWS_BEGIN__"
RESULT_END = "__OPENPROJECT_DELIVERY_ART_VIEWS_END__"
INITIATIVE_LINEAGE_CONTRACT_PATH = [
  File.expand_path("delivery-art-initiative-lineage.json", __dir__),
  File.expand_path("../delivery-art-initiative-lineage.json", __dir__)
].find { |path| File.exist?(path) }
raise "Missing delivery-art-initiative-lineage.json support file" if INITIATIVE_LINEAGE_CONTRACT_PATH.nil?
INITIATIVE_LINEAGE_CONTRACT = JSON.parse(
  File.read(INITIATIVE_LINEAGE_CONTRACT_PATH)
)

PROJECT_IDENTIFIER = "workspace-delivery-art"
BOARD_MODULE = "board_view"

PM2_TYPE_NAME = "Epic"
PI_OBJECTIVE_TYPE_NAME = "PI Objective"
RISK_TYPE_NAME = "Risk"
ACTIVE_INITIATIVE_STATUS_NAMES = ["new", "ready", "in-progress", "blocked"].freeze
RETIRED_STATUS_NAME = "retired"
EXECUTION_TYPE_NAMES = ["Feature", "User story", "Defect", "Task", "Milestone"].freeze
EXECUTION_STATUS_NAMES = ["new", "ready", "in-progress", "blocked", "parked", "done"].freeze
PM2_PHASES = ["Initiating", "Planning", "Executing", "Closing"].freeze
PI_OBJECTIVE_COMMITMENT_TYPES = ["Committed", "Stretch"].freeze
ROAM_STATES = ["Resolved", "Owned", "Accepted", "Mitigated"].freeze
ROADMAP_UNASSIGNED_VERSION_NAME = "Not yet committed to a PI".freeze
ROADMAP_RETIRED_VERSION_NAME = "Retired scope".freeze

ART_DASHBOARD_BOARD_NAME = "ART Dashboard"
PM2_BOARD_NAME = "PM² Phase Board"
EXECUTION_BOARD_NAME = "ART Execution Kanban"
PI_OBJECTIVES_BOARD_NAME = "PI Objectives"
RISK_BOARD_NAME = "ART Risk Register"
INITIATIVE_FAMILY_BOARD_NAME = "Initiative Family Board"
INITIATIVE_FAMILY_FIELD_NAME = INITIATIVE_LINEAGE_CONTRACT
  .fetch("custom_fields")
  .fetch("initiative_family")
  .fetch("name")
INITIATIVE_FAMILY_KEYS = INITIATIVE_LINEAGE_CONTRACT.fetch("families").map do |entry|
  entry.fetch("key")
end.freeze

def admin_user!
  User.admin.active.first || raise("No active OpenProject admin user is available for delivery-art view sync")
end

def project!
  Project.find_by!(identifier: PROJECT_IDENTIFIER)
end

def enable_board_module!(project)
  enabled_modules = (project.enabled_module_names + [BOARD_MODULE]).uniq
  return if enabled_modules == project.enabled_module_names

  project.enabled_module_names = enabled_modules
  project.save!
end

def refresh_project_home!(project)
  rendered = OpenprojectDeliveryArtHomeSupport.render_description
  return if project.description.to_s.strip == rendered.strip

  project.description = rendered
  project.save!
end

def execution_types!
  types = Type.where(name: EXECUTION_TYPE_NAMES).index_by(&:name)
  missing = EXECUTION_TYPE_NAMES.reject { |name| types.key?(name) }
  raise "Missing execution types for delivery-art views: #{missing.join(', ')}" if missing.any?

  EXECUTION_TYPE_NAMES.map { |name| types.fetch(name) }
end

def execution_statuses!
  statuses = Status.where(name: EXECUTION_STATUS_NAMES).index_by(&:name)
  missing = EXECUTION_STATUS_NAMES.reject { |name| statuses.key?(name) }
  raise "Missing execution statuses for delivery-art views: #{missing.join(', ')}" if missing.any?

  EXECUTION_STATUS_NAMES.map { |name| statuses.fetch(name) }
end

def pm2_type!
  Type.find_by!(name: PM2_TYPE_NAME)
end

def pi_objective_type!
  Type.find_by!(name: PI_OBJECTIVE_TYPE_NAME)
end

def risk_type!
  Type.find_by!(name: RISK_TYPE_NAME)
end

def configured_pi_names
  ENV.fetch("OPENPROJECT_DELIVERY_PI_NAMES", "")
     .split(",")
     .map(&:strip)
     .reject(&:empty?)
end

def existing_target_pi_names(project)
  target_pi_field = project.work_package_custom_fields.find_by(name: "Target PI")
  raise "Missing Target PI custom field for PI planning views" if target_pi_field.nil?

  WorkPackage.where(project: project)
             .filter_map do |work_package|
               work_package.custom_value_for(target_pi_field)&.value.to_s.strip.presence
             end
             .uniq
end

def contains_unassigned_target_pi?(project, target_pi_field:)
  WorkPackage.where(project: project)
             .find_each
             .any? do |work_package|
               OpenprojectDeliveryArtCustomFieldSupport.rendered_custom_value(
                 entry: work_package,
                 field: target_pi_field
               ).blank? && !retired_status?(work_package)
             end
end

def contains_retired_without_target_pi?(project, target_pi_field:)
  WorkPackage.where(project: project)
             .find_each
             .any? do |work_package|
               OpenprojectDeliveryArtCustomFieldSupport.rendered_custom_value(
                 entry: work_package,
                 field: target_pi_field
               ).blank? && retired_status?(work_package)
             end
end

def ensure_versions!(project, names)
  names.uniq.sort.map do |name|
    version = project.versions.find_or_initialize_by(name: name)
    version.status = "open" if version.respond_to?(:status=)
    version.sharing = "none" if version.respond_to?(:sharing=) && version.sharing.blank?
    version.save! if version.changed?
    version
  end
end

def version_name_for(work_package)
  if work_package.respond_to?(:version)
    work_package.version&.name
  elsif work_package.respond_to?(:fixed_version)
    work_package.fixed_version&.name
  end
end

def assign_version!(work_package, version)
  if work_package.respond_to?(:version=)
    work_package.version = version
  elsif work_package.respond_to?(:fixed_version=)
    work_package.fixed_version = version
  else
    raise "Work package #{work_package.id} does not support version assignment"
  end
end

def retired_status?(work_package)
  work_package.status&.name.to_s.casecmp?(RETIRED_STATUS_NAME)
end

def desired_roadmap_version_name_for(work_package, target_pi:)
  return target_pi if target_pi.present?
  return ROADMAP_RETIRED_VERSION_NAME if retired_status?(work_package)

  ROADMAP_UNASSIGNED_VERSION_NAME
end

def reconcile_target_pi_versions!(project:, target_pi_field:, versions:)
  versions_by_name = versions.index_by(&:name)
  changes = []

  WorkPackage.where(project: project).includes(:version).reorder(:id).find_each do |work_package|
    target_pi = OpenprojectDeliveryArtCustomFieldSupport.rendered_custom_value(
      entry: work_package,
      field: target_pi_field
    )
    desired_version_name = desired_roadmap_version_name_for(work_package, target_pi: target_pi)
    desired_version = versions_by_name.fetch(desired_version_name)
    current_version_name = version_name_for(work_package)
    desired_version_name = desired_version&.name
    next if current_version_name == desired_version_name

    assign_version!(work_package, desired_version)
    work_package.save!
    changes << {
      id: work_package.id,
      subject: work_package.subject,
      from_version: current_version_name,
      to_version: desired_version_name,
      target_pi: target_pi
    }
  end

  changes
end

# The standard board service inserts a starter query. Our columns already
# supply their own queries, so use the same empty-board hook as OpenProject.
class Boards::DeliveryBoardCreateService < Boards::BaseCreateService
  private

  def no_widgets_initially?
    true
  end
end

class DeliveryViews
  SORT = [%w[manual_sorting asc], %w[id asc]].freeze
  LANES = {
    ART_DASHBOARD_BOARD_NAME => "ART Dashboard / ",
    PM2_BOARD_NAME => "PM² Phase / ",
    EXECUTION_BOARD_NAME => "ART Execution / ",
    PI_OBJECTIVES_BOARD_NAME => "PI Objectives / ",
    RISK_BOARD_NAME => "ART Risks / ",
    INITIATIVE_FAMILY_BOARD_NAME => "Initiative Family / "
  }.freeze

  def initialize(project)
    @project = project
    @boards = {}
    @queries = {}
    @query_names = {}
    # A matching name alone never grants ownership of a saved query.
    Boards::Grid.where(project: project, name: LANES.keys).lock.each do |board|
      raise "Ambiguous delivery board #{board.name}" if @boards.key?(board.name)
      raise "Unexpected delivery board type" unless board.board_type == :free && board.user_id.nil?

      @boards[board.name] = board
      linked = board.contained_queries.where(project: project, user: User.current, public: true).lock.index_by(&:id)
      board.widgets.each do |widget|
        query = linked[widget.options["queryId"]]
        unless widget.identifier == "work_package_query" && query &&
               query.name.start_with?(LANES.fetch(board.name)) && !@queries.key?(query.name)
          raise "Unrecognized or duplicate column on #{board.name}. Review its saved list before syncing."
        end
        @queries[query.name] = query
        @query_names[query.id] = query.name
      end
    end
  end

  def query!(name:, filters:)
    query = @queries[name]
    if query
      return query if query.filters.map(&:to_hash) == filters && query.sort_criteria == SORT

      result = Queries::UpdateService.new(user: User.current, model: query).call(
        sort_criteria: SORT, filters: filters
      )
    else
      result = Queries::CreateService.new(user: User.current).call(
        project: @project, name: name, public: true, sort_criteria: SORT, filters: filters
      )
    end
    raise "Failed to sync query #{name.inspect}: #{result.errors.full_messages.join(', ')}" unless result.success?

    result.result
  end

  def board!(name:, widgets:)
    board = @boards[name]
    return if board.nil? && widgets.empty?

    unless board
      result = Boards::DeliveryBoardCreateService.new(user: User.current).call(
        project: @project, name: name, attribute: "basic"
      )
      raise "Failed to create board #{name.inspect}: #{result.errors.full_messages.join(', ')}" unless result.success?

      board = result.result
    end

    existing = board.widgets.index_by { |widget| widget.options.fetch("queryId") }
    columns = widgets.map.with_index do |widget, index|
      id = widget.fetch(:query).id
      Grids::Widget.new(
        id: existing[id]&.id,
        start_row: 1, end_row: 2, start_column: index + 1, end_column: index + 2,
        identifier: "work_package_query",
        options: { "queryId" => id, "filters" => widget.fetch(:filters) }
      )
    end
    removed = existing.keys - widgets.map { |widget| widget.fetch(:query).id }
    removed.each do |id|
      next if name == PI_OBJECTIVES_BOARD_NAME && @query_names.fetch(id).match?(%r{\API Objectives / .+ / (committed|stretch)\z})

      raise "Unexpected extra column on #{name}. Review the board before syncing."
    end

    count = [columns.size, 1].max
    unchanged = columns.all? do |column|
      previous = existing[column.options.fetch("queryId")]
      previous && previous.attributes.except("grid_id") == column.attributes.except("grid_id")
    end
    if board.row_count == 1 && board.column_count == count && removed.empty? && unchanged
      return board
    end

    result = Grids::UpdateService.new(user: User.current, model: board).call(
      row_count: 1, column_count: count, widgets: columns
    )
    raise "Failed to sync board #{name.inspect}: #{result.errors.full_messages.join(', ')}" unless result.success?

    result.result
  end
end

def execution_filters(status:, execution_types:)
  [
    { status_id: { operator: "=", values: [status.id.to_s] } },
    { type_id: { operator: "=", values: execution_types.map { |type| type.id.to_s } } }
  ]
end

def ensure_custom_option_value!(field:, value:)
  option =
    if field.respond_to?(:custom_options)
      field.custom_options.find { |entry| entry.value.to_s == value }
    end
  raise "Missing option #{value.inspect} for custom field #{field.name.inspect}" if option.nil?

  option.id.to_s
end

def pm2_phase_filters(pm2_type:, pm2_phase_field:, phase_name:)
  [
    { type_id: { operator: "=", values: [pm2_type.id.to_s] } },
    {
      "cf_#{pm2_phase_field.id}": {
        operator: "=",
        values: [ensure_custom_option_value!(field: pm2_phase_field, value: phase_name)]
      }
    }
  ]
end

def retired_initiative_filters(pm2_type:, retired_status:)
  [
    { type_id: { operator: "=", values: [pm2_type.id.to_s] } },
    { status_id: { operator: "=", values: [retired_status.id.to_s] } }
  ]
end

def initiative_family_filters(pm2_type:, initiative_family_field:, family_key:)
  [
    { type_id: { operator: "=", values: [pm2_type.id.to_s] } },
    {
      "cf_#{initiative_family_field.id}": {
        operator: "=",
        values: [ensure_custom_option_value!(field: initiative_family_field, value: family_key)]
      }
    }
  ]
end

def pi_objective_filters(version:, pi_objective_type:, target_pi_field:, pi_objective_type_field:, commitment_type:)
  [
    { "cf_#{target_pi_field.id}": { operator: "=", values: [version.name] } },
    { type_id: { operator: "=", values: [pi_objective_type.id.to_s] } },
    {
      "cf_#{pi_objective_type_field.id}": {
        operator: "=",
        values: [ensure_custom_option_value!(field: pi_objective_type_field, value: commitment_type)]
      }
    }
  ]
end

def active_initiative_filters(pm2_type:, statuses:)
  [
    { type_id: { operator: "=", values: [pm2_type.id.to_s] } },
    { status_id: { operator: "=", values: statuses.map { |status| status.id.to_s } } }
  ]
end

def committed_objective_filters(pi_objective_type:, pi_objective_type_field:)
  [
    { type_id: { operator: "=", values: [pi_objective_type.id.to_s] } },
    {
      "cf_#{pi_objective_type_field.id}": {
        operator: "=",
        values: [ensure_custom_option_value!(field: pi_objective_type_field, value: "Committed")]
      }
    }
  ]
end

def risk_filters(risk_type:)
  [
    { type_id: { operator: "=", values: [risk_type.id.to_s] } }
  ]
end

def risk_filters_by_roam(risk_type:, roam_field:, roam_state:)
  [
    { type_id: { operator: "=", values: [risk_type.id.to_s] } },
    {
      "cf_#{roam_field.id}": {
        operator: "=",
        values: [ensure_custom_option_value!(field: roam_field, value: roam_state)]
      }
    }
  ]
end

admin_user = admin_user!
User.current = admin_user

project = project!
enable_board_module!(project)
refresh_project_home!(project)
roam_field = project.work_package_custom_fields.find_by(name: "ROAM State")
raise "Missing ROAM State custom field for risk views" if roam_field.nil?
target_pi_field = project.work_package_custom_fields.find_by(name: "Target PI")
raise "Missing Target PI custom field for PI planning views" if target_pi_field.nil?
pm2_phase_field = project.work_package_custom_fields.find_by(name: "PM² Phase")
raise "Missing PM² Phase custom field for PM² board views" if pm2_phase_field.nil?
initiative_family_field = project.work_package_custom_fields.find_by(name: INITIATIVE_FAMILY_FIELD_NAME)
raise "Missing Initiative Family custom field for initiative-family views" if initiative_family_field.nil?
pi_objective_type_field = project.work_package_custom_fields.find_by(name: "PI Objective Type")
raise "Missing PI Objective Type custom field for PI objective views" if pi_objective_type_field.nil?

pi_names = (configured_pi_names + existing_target_pi_names(project)).uniq
pi_names << ROADMAP_UNASSIGNED_VERSION_NAME if contains_unassigned_target_pi?(project, target_pi_field: target_pi_field)
pi_names << ROADMAP_RETIRED_VERSION_NAME if contains_retired_without_target_pi?(project, target_pi_field: target_pi_field)
versions = ensure_versions!(project, pi_names)
pi_versions = versions.reject do |version|
  [ROADMAP_UNASSIGNED_VERSION_NAME, ROADMAP_RETIRED_VERSION_NAME].include?(version.name)
end

normalized_list_custom_values = OpenprojectDeliveryArtCustomFieldSupport.normalize_list_storage!(project: project)
version_projection_changes = reconcile_target_pi_versions!(
  project: project,
  target_pi_field: target_pi_field,
  versions: versions
)

# Serialize the generated views by project. Readers see the previous complete
# set until all query, board and column updates commit together.
result = project.with_lock do
  views = DeliveryViews.new(project)

  active_initiative_statuses = Status.where(name: ACTIVE_INITIATIVE_STATUS_NAMES).index_by(&:name)
  missing_active_initiative_statuses = ACTIVE_INITIATIVE_STATUS_NAMES.reject { |name| active_initiative_statuses.key?(name) }
  raise "Missing active initiative statuses for ART dashboard: #{missing_active_initiative_statuses.join(', ')}" if missing_active_initiative_statuses.any?

  active_initiatives_filters = active_initiative_filters(
    pm2_type: pm2_type!,
    statuses: ACTIVE_INITIATIVE_STATUS_NAMES.map { |name| active_initiative_statuses.fetch(name) }
  )
  active_initiatives_query = views.query!(
    name: "ART Dashboard / active initiatives",
    filters: active_initiatives_filters
  )

  committed_objectives_filters = committed_objective_filters(
    pi_objective_type: pi_objective_type!,
    pi_objective_type_field: pi_objective_type_field
  )
  committed_objectives_query = views.query!(
    name: "ART Dashboard / committed objectives",
    filters: committed_objectives_filters
  )

  active_execution_filters = execution_filters(status: Status.find_by!(name: "in-progress"), execution_types: execution_types!)
  active_execution_query = views.query!(
    name: "ART Dashboard / active execution",
    filters: active_execution_filters
  )

  blocked_execution_filters = execution_filters(status: Status.find_by!(name: "blocked"), execution_types: execution_types!)
  blocked_execution_query = views.query!(
    name: "ART Dashboard / blocked execution",
    filters: blocked_execution_filters
  )

  owned_risks_filters = risk_filters_by_roam(risk_type: risk_type!, roam_field: roam_field, roam_state: "Owned")
  owned_risks_query = views.query!(
    name: "ART Dashboard / owned risks",
    filters: owned_risks_filters
  )

  parked_work_filters = execution_filters(status: Status.find_by!(name: "parked"), execution_types: execution_types!)
  parked_work_query = views.query!(
    name: "ART Dashboard / parked work",
    filters: parked_work_filters
  )

  dashboard_board = views.board!(
    name: ART_DASHBOARD_BOARD_NAME,
    widgets: [
      { query: active_initiatives_query, filters: active_initiatives_filters },
      { query: committed_objectives_query, filters: committed_objectives_filters },
      { query: active_execution_query, filters: active_execution_filters },
      { query: blocked_execution_query, filters: blocked_execution_filters },
      { query: owned_risks_query, filters: owned_risks_filters },
      { query: parked_work_query, filters: parked_work_filters }
    ]
  )

  pm2_queries = []
  retired_initiative_status = Status.find_by!(name: RETIRED_STATUS_NAME)
  pm2_board = views.board!(
    name: PM2_BOARD_NAME,
    widgets: [
      *PM2_PHASES.map do |phase_name|
        filters = pm2_phase_filters(pm2_type: pm2_type!, pm2_phase_field: pm2_phase_field, phase_name: phase_name)
        query = views.query!(
          name: "PM² Phase / #{phase_name}",
          filters: filters
        )
        pm2_queries << query
        { query: query, filters: filters }
      end,
      begin
        filters = retired_initiative_filters(
          pm2_type: pm2_type!,
          retired_status: retired_initiative_status
        )
        query = views.query!(
          name: "PM² Phase / Retired",
          filters: filters
        )
        pm2_queries << query
        { query: query, filters: filters }
      end
    ]
  )

  execution_types = execution_types!
  execution_statuses = execution_statuses!
  pi_objective_type = pi_objective_type!
  risk_type = risk_type!
  execution_widgets = execution_statuses.map do |status|
    filters = execution_filters(status: status, execution_types: execution_types)
    query = views.query!(
      name: "ART Execution / #{status.name}",
      filters: filters
    )

    { query: query, filters: filters }
  end

  execution_board = views.board!(
    name: EXECUTION_BOARD_NAME,
    widgets: execution_widgets
  )

  pi_objective_queries = []
  pi_objective_widgets = pi_versions.flat_map do |version|
    PI_OBJECTIVE_COMMITMENT_TYPES.map do |commitment_type|
      filters = pi_objective_filters(
        version: version,
        pi_objective_type: pi_objective_type,
        target_pi_field: target_pi_field,
        pi_objective_type_field: pi_objective_type_field,
        commitment_type: commitment_type
      )
      query = views.query!(
        name: "PI Objectives / #{version.name} / #{commitment_type.downcase}",
        filters: filters
      )
      pi_objective_queries << query
      { query: query, filters: filters }
    end
  end

  pi_objective_board = views.board!(
    name: PI_OBJECTIVES_BOARD_NAME,
    widgets: pi_objective_widgets
  )

  risk_queries = []
  risk_widgets = ROAM_STATES.map do |roam_state|
    filters = risk_filters_by_roam(risk_type: risk_type, roam_field: roam_field, roam_state: roam_state)
    query = views.query!(
      name: "ART Risks / #{roam_state}",
      filters: filters
    )
    risk_queries << query
    { query: query, filters: filters }
  end

  risk_board = views.board!(
    name: RISK_BOARD_NAME,
    widgets: risk_widgets
  )

  initiative_family_queries = []
  initiative_family_board = views.board!(
    name: INITIATIVE_FAMILY_BOARD_NAME,
    widgets: INITIATIVE_FAMILY_KEYS.map do |family_key|
      filters = initiative_family_filters(
        pm2_type: pm2_type!,
        initiative_family_field: initiative_family_field,
        family_key: family_key
      )
      query = views.query!(
        name: "Initiative Family / #{family_key}",
        filters: filters
      )
      initiative_family_queries << query
      { query: query, filters: filters }
    end
  )

  project.reload

  {
    project: {
      id: project.id,
      identifier: project.identifier,
      name: project.name,
      enabled_modules: project.enabled_module_names
    },
    versions: versions.map do |version|
      {
        id: version.id,
        name: version.name,
        status: version.respond_to?(:status) ? version.status : nil
      }
    end,
    boards: [
      dashboard_board,
      pm2_board,
      execution_board,
      pi_objective_board,
      risk_board,
      initiative_family_board
    ].compact.map do |board|
      {
        id: board.id,
        name: board.name,
        type: board.options.with_indifferent_access[:type],
        widget_count: board.widgets.count
      }
    end,
    queries: [
      active_initiatives_query,
      committed_objectives_query,
      active_execution_query,
      blocked_execution_query,
      owned_risks_query,
      parked_work_query,
      *pm2_queries,
      *execution_widgets.map { |widget| widget[:query] },
      *pi_objective_queries,
      *risk_queries,
      *initiative_family_queries
    ].map do |query|
      {
        id: query.id,
        name: query.name
      }
    end,
    normalized_list_custom_values: {
      count: normalized_list_custom_values.length,
      fields: normalized_list_custom_values.group_by { |entry| entry.fetch(:field_name) }.transform_values(&:length).sort.to_h
    },
    version_projection: {
      count: version_projection_changes.length,
      by_target_pi: version_projection_changes.group_by { |entry| entry.fetch(:target_pi) || "_none_" }.transform_values(&:length).sort.to_h,
      sample: version_projection_changes.first(20)
    },
    notes: if versions.empty?
             [
               "No PI versions exist yet; PI objective lanes will appear after PI names are supplied or delivery records carry Target PI values. Team-and-iteration planning remains a read-model surface, not a managed board."
             ]
           else
             []
           end
  }
end

puts RESULT_BEGIN
puts JSON.pretty_generate(result)
puts RESULT_END
