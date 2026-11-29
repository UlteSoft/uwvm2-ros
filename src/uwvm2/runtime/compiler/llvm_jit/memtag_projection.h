// Copyright (c) 2026 UlteSoft. Licensed under APL-2.0 (see LICENSE).
#pragma once
#include <llvm/Analysis/ValueTracking.h>
#include <llvm/IR/Constants.h>
#include <llvm/IR/Instructions.h>
#include <llvm/IR/Module.h>
#include <llvm/IR/PassManager.h>
#include <llvm/Support/KnownBits.h>

namespace uwvm2::runtime::compiler::llvm_jit
{
    // A bounded array index may overlap the low bits of its tagged base.
    // Ordinary addition is required, but the index cannot affect the tag
    // if the largest possible low-bit sum cannot carry into the tag field.
    struct memtag_projection_pass : ::llvm::PassInfoMixin<memtag_projection_pass>
    {
        ::llvm::PreservedAnalyses run(::llvm::Function& function, ::llvm::FunctionAnalysisManager&)
        {
            auto const& layout{function.getDataLayout()};
            bool changed{};
            for(auto& block : function) for(auto& instruction : block)
            {
                if(instruction.getOpcode() != ::llvm::Instruction::LShr ||
                   !instruction.getMetadata("uwvm.memtag.extract")) { continue; }
                auto* const shift{::llvm::dyn_cast<::llvm::ConstantInt>(instruction.getOperand(1))};
                auto* const add{::llvm::dyn_cast<::llvm::BinaryOperator>(instruction.getOperand(0))};
                if(!shift || !add || add->getOpcode() != ::llvm::Instruction::Add) { continue; }
                auto const width{shift->getBitWidth()};
                auto const start{shift->getLimitedValue()};
                if((width != 32u && width != 64u) || !start || start > width - 4u) { continue; }
                auto const low{::llvm::APInt::getLowBitsSet(width, static_cast<unsigned>(start))};
                auto const left{::llvm::computeKnownBits(add->getOperand(0), layout).getMaxValue()};
                auto const right{::llvm::computeKnownBits(add->getOperand(1), layout).getMaxValue()};
                // Subtraction in the low field avoids overflow in the proof.
                if((left & low).ugt(low - (right & low))) { continue; }
                ::llvm::Value* base{};
                if(right.ule(low)) { base = add->getOperand(0); }
                else if(left.ule(low)) { base = add->getOperand(1); }
                if(!base) { continue; }
                // The discarded low bits of the base can be nonzero even
                // when those of the sum are zero.
                instruction.setIsExact(false);
                instruction.setOperand(0, base);
                changed = true;
            }
            return changed ? ::llvm::PreservedAnalyses::none() : ::llvm::PreservedAnalyses::all();
        }
    };
}
