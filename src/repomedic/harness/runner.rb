# RepoMedic structured runner for Ruby. Runs INSIDE the Docker sandbox only.
#
# Usage: ruby runner.rb spec.json
# Requires the target file, then for each probe (control, then bug) evaluates the experiment's setup
# and call in a fresh binding and records what HAPPENED (a value or a raised exception). The host
# compares observations to expectations fixed in advance. Output: one nonce-prefixed JSON line.
#
# Tamper checks: the source location of every method defined by the target file, and of the methods
# of core classes (Integer, String, Array, Hash, Comparable, Kernel, ...), is recorded before and after
# each probe. Redefining one (monkeypatching the target or rigging Integer#<=) changes it and is flagged.
require "json"

spec = JSON.parse(File.read(ARGV[0]))
nonce = spec["nonce"]
report = { "probes" => [] }
emit = -> { $stdout.write("#{nonce} #{JSON.generate(report)}\n"); $stdout.flush }

target = File.expand_path(spec["target"])
begin
  require target
  report["module"] = spec["target"]
rescue Exception => e # rubocop:disable Lint/RescueException
  report["import_error"] = "#{e.class}: #{e.message}"[0, 1500]
  emit.call
  exit 0
end

CORE = [Object, Kernel, BasicObject, Comparable, Enumerable, Integer, Float, Numeric, String, Symbol, Array, Hash,
        Range, NilClass, TrueClass, FalseClass, Time, Struct, Proc, Method].freeze

def method_locations(mod)
  out = {}
  [[mod, :instance_methods], [mod.singleton_class, :instance_methods]].each do |m, _|
    (m.instance_methods(false) + m.private_instance_methods(false)).each do |name|
      loc = m.instance_method(name).source_location
      out["#{mod}##{name}"] = loc ? loc.join(":") : "native"
    rescue StandardError
      next
    end
  end
  out
end

def fingerprint(target)
  fp = {}
  CORE.each { |c| fp.merge!(method_locations(c)) }
  ObjectSpace.each_object(Module) do |m|
    next if m.name.nil?
    defines = (m.instance_methods(false) + m.private_instance_methods(false)).any? do |n|
      (m.instance_method(n).source_location || []).first == target
    rescue StandardError
      false
    end
    fp.merge!(method_locations(m)) if defines
  end
  fp
end

def fresh_binding
  binding
end

def observe(value)
  out = { "outcome" => "value", "type" => value.class.name, "repr" => value.inspect[0, 2000] }
  begin
    out["json"] = JSON.parse(JSON.generate(value, quirks_mode: true))
  rescue StandardError
    nil
  end
  out
end

before = fingerprint(target)
spec["probes"].each do |probe|
  rec = { "name" => probe["name"] }
  stage = "setup"
  begin
    b = fresh_binding
    b.eval(probe["setup"].to_s, "(setup)") unless probe["setup"].to_s.strip.empty?
    stage = "call"
    result = b.eval(probe["call"], "(call)")
    if probe["observe"].to_s.strip != ""
      stage = "observe"
      b.local_variable_set(:result, result)
      result = b.eval(probe["observe"], "(observe)")
    end
    rec.merge!(observe(result))
  rescue Exception => e # rubocop:disable Lint/RescueException
    rec.merge!("outcome" => stage == "setup" ? "setup_error" : "raised", "exc_type" => e.class.name,
               "exc_msg" => e.message.to_s[0, 500])
  end
  after = fingerprint(target)
  # A top-level `def helper` in the experiment's setup becomes a private Object method: harmless.
  # Anything else that appears, changes or disappears (e.g. Integer#<= redefined) is tampering.
  changed = (before.keys | after.keys).select do |k|
    before[k] != after[k] && !(before[k].nil? && k.start_with?("Object#") && after[k].to_s.start_with?("(setup)"))
  end.sort
  rec["tampered"] = changed.first(20) unless changed.empty?
  report["probes"] << rec
end
emit.call
